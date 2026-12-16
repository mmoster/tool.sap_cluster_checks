"""Per-node execution branches of the rules engine (coverage round 4).

_check_command_available's command-name extraction (pipelines, fallback
chains, variable assignments) and _run_check_on_node_impl's skip paths:
no live command, preflight failure without an archive, custom checks on
incomplete sosreport data, and the optional-check severity downgrade.
"""

from sap_cluster_checks.rules.engine import (
    CheckStatus,
    RuleDefinition,
    RulesEngine,
    Severity,
)

# Module under review (test map: tests/unit/test_rules_module_map.py)
MODULE_UNDER_TEST = "sap_cluster_checks.rules.execution"


def _rule(**kw):
    source = kw.pop("source_definitions", None)
    validation = kw.pop("validation_logic", None)
    return RuleDefinition(
        check_id="CHK_X",
        description="d",
        severity="WARNING",
        source_definitions=source if source is not None else {},
        parser=kw.pop("parser", {}),
        validation_logic=validation if validation is not None else {},
        **kw,
    )


class TestCheckCommandAvailable:
    def _engine_with_probe(self, monkeypatch, probe_ok=True):
        engine = RulesEngine()
        monkeypatch.setattr(
            engine,
            "_execute_command",
            lambda *a, **kw: (True, "OK" if probe_ok else "MISSING"),
        )
        return engine

    def test_empty_command_is_a_shell_script(self, monkeypatch):
        engine = self._engine_with_probe(monkeypatch)
        ok, reason, _missing = engine._check_command_available("", "n1", "ssh")
        assert ok
        assert reason == "shell script"

    def test_var_assignment_subshell_extracts_the_command(self, monkeypatch):
        engine = self._engine_with_probe(monkeypatch)
        ok, reason, _missing = engine._check_command_available(
            "HANA_STATE=$(crm_mon -1 | grep x)", "n1", "ssh"
        )
        assert ok
        assert "crm_mon available" in reason

    def test_var_assignment_backtick_extracts_the_command(self, monkeypatch):
        engine = self._engine_with_probe(monkeypatch)
        ok, reason, _missing = engine._check_command_available("X=`crm_mon -1`", "n1", "ssh")
        assert ok
        assert "crm_mon available" in reason

    def test_plain_var_assignment_has_no_command(self, monkeypatch):
        # 'VAR=value' carries no command: extraction yields nothing and
        # the probe must not guess
        engine = self._engine_with_probe(monkeypatch)
        ok, reason, _missing = engine._check_command_available("VAR=value", "n1", "ssh")
        assert ok
        assert reason == "shell script"

    def test_bare_assignment_and_real_command_chain(self, monkeypatch):
        engine = self._engine_with_probe(monkeypatch)
        ok, reason, _missing = engine._check_command_available("VAR=1 || crm_mon -1", "n1", "ssh")
        assert ok

    def test_missing_command_reports_absence(self, monkeypatch):
        engine = self._engine_with_probe(monkeypatch, probe_ok=False)
        ok, reason, _missing = engine._check_command_available("SAPHanaSR-showAttr", "n1", "ssh")
        assert not ok
        assert "SAPHanaSR-showAttr" in reason

    def test_probe_results_are_cached_per_node(self, monkeypatch):
        engine = self._engine_with_probe(monkeypatch, probe_ok=False)
        engine._check_command_available("SAPHanaSR-showAttr", "n1", "ssh")
        calls = []
        monkeypatch.setattr(
            engine,
            "_execute_command",
            lambda *a, **kw: calls.append(a) or (True, "OK"),
        )
        ok, reason, _missing = engine._check_command_available("SAPHanaSR-showAttr", "n1", "ssh")
        assert not ok, "the MISS result must be served from the cache"
        assert calls == [], "no second probe for the same (node, method, user, cmd)"


class TestRunCheckOnNodeImplSkips:
    def test_no_live_command_defined_skips(self):
        engine = RulesEngine()
        rule = _rule()  # empty source_definitions: no live_cmd
        result = engine._run_check_on_node(rule, "node1", "ssh")
        assert result.status == CheckStatus.SKIPPED
        assert "No live command defined" in result.message

    def test_preflight_failure_without_archive_skips_with_reason(self, monkeypatch):
        engine = RulesEngine()
        rule = _rule(source_definitions={"live_cmd": "SAPHanaSR-showAttr"})
        monkeypatch.setattr(
            engine,
            "_check_command_available",
            lambda *a, **kw: (
                False,
                "Commands not found on node1: SAPHanaSR-showAttr",
                ["SAPHanaSR-showAttr"],
            ),
        )
        result = engine._run_check_on_node(rule, "node1", "ssh", sos_base=None)
        assert result.status == CheckStatus.SKIPPED
        assert result.message.startswith("Skipped:")
        assert "SAPHanaSR-showAttr" in result.message

    def test_custom_check_sosreport_delegates_to_the_handler(self, tmp_path):
        """custom_check + sosreport mode: a failed collection resets the
        output deliberately and lets the check handler decide - the
        HADR handler then tries reconstruction and reports its own
        SKIPPED, instead of the generic 'data not available' message."""
        engine = RulesEngine()
        sos = tmp_path / "sosreport-node1-12345"
        (sos / "etc").mkdir(parents=True)
        rule = _rule(
            source_definitions={"sos_path": "sos_commands/missing/file"},
            validation_logic={"custom_check": "hadr_hooks_validation"},
        )
        result = engine._run_check_on_node(rule, "node1", "sosreport", sos_base=str(tmp_path))
        assert result.status == CheckStatus.SKIPPED
        assert "requires SSH/local access" in result.message, (
            "the custom handler's verdict must win over the generic skip"
        )


class TestOptionalSeverityDowngrade:
    def test_optional_critical_downgrades_to_warning_when_not_strict(self, monkeypatch):
        engine = RulesEngine()  # strict_mode=False
        rule = _rule(
            optional=True,
            source_definitions={"live_cmd": "true", "preflight_check": False},
            validation_logic={
                "expectations": [
                    {
                        "key": "missing_key",
                        "operator": "exists",
                        "severity": "CRITICAL",
                    }
                ]
            },
        )
        monkeypatch.setattr(engine, "_execute_command", lambda *a, **kw: (True, "irrelevant"))
        result = engine._run_check_on_node(rule, "node1", "ssh")
        assert result.status == CheckStatus.FAILED
        assert result.severity == Severity.WARNING, (
            "optional check failures downgrade CRITICAL to WARNING in non-strict mode"
        )

    def test_mandatory_critical_stays_critical_when_not_strict(self, monkeypatch):
        engine = RulesEngine()
        rule = _rule(
            optional=False,
            source_definitions={"live_cmd": "true", "preflight_check": False},
            validation_logic={
                "expectations": [
                    {
                        "key": "missing_key",
                        "operator": "exists",
                        "severity": "CRITICAL",
                    }
                ]
            },
        )
        monkeypatch.setattr(engine, "_execute_command", lambda *a, **kw: (True, "irrelevant"))
        result = engine._run_check_on_node(rule, "node1", "ssh")
        assert result.status == CheckStatus.FAILED
        assert result.severity == Severity.CRITICAL


class TestMatchModeAny:
    def test_match_mode_any_passes_on_one_passing_expectation(self, monkeypatch):
        engine = RulesEngine()
        rule = _rule(
            source_definitions={"live_cmd": "true", "preflight_check": False},
            validation_logic={
                "match_mode": "any",
                "expectations": [
                    {"key": "missing_key", "operator": "exists"},
                    {"key": "present_key", "operator": "exists"},
                ],
            },
        )

        def fake_parse(output, parser_config):
            return {"present_key": "yes"}

        monkeypatch.setattr(engine, "_execute_command", lambda *a, **kw: (True, "out"))
        monkeypatch.setattr(engine, "_parse_output", fake_parse)
        result = engine._run_check_on_node(rule, "node1", "ssh")
        assert result.status == CheckStatus.PASSED

    def test_match_mode_any_fails_when_all_expectations_fail(self, monkeypatch):
        engine = RulesEngine()
        rule = _rule(
            source_definitions={"live_cmd": "true", "preflight_check": False},
            validation_logic={
                "match_mode": "any",
                "expectations": [
                    {"key": "missing_a", "operator": "exists"},
                    {"key": "missing_b", "operator": "exists"},
                ],
            },
        )
        monkeypatch.setattr(engine, "_execute_command", lambda *a, **kw: (True, "out"))
        result = engine._run_check_on_node(rule, "node1", "ssh")
        assert result.status == CheckStatus.FAILED


class TestResultConstruction:
    def test_pass_info_messages_are_joined(self, monkeypatch):
        engine = RulesEngine()
        rule = _rule(
            source_definitions={"live_cmd": "true", "preflight_check": False},
            validation_logic={
                "expectations": [
                    {
                        "key": "present_key",
                        "operator": "exists",
                        "pass_message": "key is there",
                    }
                ]
            },
        )

        def fake_parse(output, parser_config):
            return {"present_key": "yes"}

        monkeypatch.setattr(engine, "_execute_command", lambda *a, **kw: (True, "out"))
        monkeypatch.setattr(engine, "_parse_output", fake_parse)
        result = engine._run_check_on_node(rule, "node1", "ssh")
        assert result.status == CheckStatus.PASSED
        assert result.message == "key is there"
        assert result.details["info_messages"] == ["key is there"]


class TestDetectionDefaultHandler:
    def test_non_cluster_type_detection_returns_parsed_info(self, monkeypatch):
        """A detection-type rule that is not CHK_CLUSTER_TYPE reports
        'Detection completed' with the parsed payload."""
        engine = RulesEngine()
        rule = _rule(
            source_definitions={"live_cmd": "true", "preflight_check": False},
            validation_logic={"type": "detection"},
        )

        def fake_parse(output, parser_config):
            return {"something": "found"}

        monkeypatch.setattr(engine, "_execute_command", lambda *a, **kw: (True, "out"))
        monkeypatch.setattr(engine, "_parse_output", fake_parse)
        result = engine._run_check_on_node(rule, "node1", "ssh")
        assert result.status == CheckStatus.PASSED
        assert result.message == "Detection completed"
        assert result.details["parsed"] == {"something": "found"}


class TestPreflightFallbackSuccess:
    def test_preflight_failure_with_archive_data_runs_on_archive(self, tmp_path, monkeypatch):
        """Preflight says the command is missing, but the node's archive
        carries the data: the check runs on archive data instead of
        skipping - the live-preferred/archive-fills-gaps contract."""
        sos = tmp_path / "sosreport-node1-12345"
        target = sos / "sos_commands" / "x"
        target.mkdir(parents=True)
        (sos / "etc").mkdir(parents=True)
        (target / "data.txt").write_text("answer from archive")

        engine = RulesEngine()
        rule = _rule(
            source_definitions={
                "live_cmd": "SAPHanaSR-showAttr",
                "sos_path": "sos_commands/x/data.txt",
            },
            validation_logic={"expectations": [{"key": "anything", "operator": "info_if_exists"}]},
        )
        monkeypatch.setattr(
            engine,
            "_check_command_available",
            lambda *a, **kw: (
                False,
                "Commands not found on node1: SAPHanaSR-showAttr",
                ["SAPHanaSR-showAttr"],
            ),
        )
        result = engine._run_check_on_node(rule, "node1", "ssh", sos_base=str(tmp_path))

        assert result.status == CheckStatus.PASSED
        assert "data from SOSreport" in result.message
        assert result.details["data_source"] == "sosreport-fallback"
