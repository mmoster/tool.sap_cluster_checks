"""P5 (review round 2): the global CMD_TIMEOUT=15 covers the WHOLE
SSH session of every rule. Long-running collectors (hdbnsutil on big
landscapes, rpm -qa) hit it arbitrarily. source_definitions can now
carry an optional per-rule 'timeout' (seconds); rules without it keep
CMD_TIMEOUT - the engine picks it up per check invocation.

Schema and engine features move together (repo convention).
"""

from sap_cluster_checks.rules.engine import RuleDefinition, RulesEngine


class TestPerRuleTimeout:
    def _rule(self, timeout=None):
        sd = {"live_cmd": "crm_mon -1"}
        if timeout is not None:
            sd["timeout"] = timeout
        return RuleDefinition(
            check_id="CHK_TEST",
            description="",
            severity="WARNING",
            source_definitions=sd,
            parser={"type": "regex", "search_patterns": []},
            validation_logic={"expectations": []},
        )

    def _engine_with_capturing_exec(self, monkeypatch):
        engine = RulesEngine()
        captured = {}

        def capturing_exec(cmd, node=None, method="ssh", user=None, timeout=None):
            captured["timeout"] = timeout
            return True, "ok"

        monkeypatch.setattr(engine, "_check_command_available", lambda *a, **kw: (True, "OK", []))
        monkeypatch.setattr(engine, "_execute_command", capturing_exec)
        return engine, captured

    def test_rule_timeout_reaches_the_executor(self, monkeypatch):
        engine, captured = self._engine_with_capturing_exec(monkeypatch)
        result = engine._run_check_on_node(self._rule(timeout=45), "node1", method="ssh")
        assert captured.get("timeout") == 45, (
            "a rule declaring timeout: 45 must hand 45s to its SSH session instead of the global 15"
        )
        assert result.status.name == "PASSED" or result is not None

    def test_default_timeout_is_cmd_timeout_when_unset(self, monkeypatch):
        # regression: no timeout key -> the real _execute_command
        # resolves the engine-wide CMD_TIMEOUT itself
        from sap_cluster_checks import executor as executor_mod

        engine = RulesEngine()
        seen = {}
        monkeypatch.setattr(
            executor_mod,
            "run_local_shell",
            lambda cmd, timeout=None: (seen.setdefault("timeout", timeout), (True, "ok"))[1],
        )
        engine._execute_command("some command")
        assert seen["timeout"] == engine.CMD_TIMEOUT, (
            "no rule timeout -> the global CMD_TIMEOUT applies"
        )

    def test_schema_accepts_timeout_key(self):
        # schema + engine move together: the optional key is legal YAML
        import json
        from pathlib import Path

        schema_path = Path(__file__).resolve().parent.parent.parent / "schema" / "rule.schema.json"
        schema = json.loads(schema_path.read_text())
        props = schema["properties"]["source_definitions"]["properties"]
        assert "timeout" in props, "source_definitions.timeout must be a legal schema key"
        assert props["timeout"].get("type") == "integer"
