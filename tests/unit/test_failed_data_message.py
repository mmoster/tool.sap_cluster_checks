"""Error-message quality for failed data collection.

A failed command with empty output (stderr suppressed in the live_cmd,
service down) used to produce 'Failed to get data: ' with a trailing
colon and no information - seen live on the restructured ndc cluster
(CHK_PROMOTED_ROLES/CHK_MASTER_SLAVE_ROLES with HANA offline,
2026-12-09). The message must carry a usable hint instead.
"""

from tool.sap_cluster_checks.rules.engine import (
    CheckStatus,
    RuleDefinition,
    RulesEngine,
)


def _rule():
    return RuleDefinition(
        check_id="CHK_TEST",
        severity="WARNING",
        description="test",
        source_definitions={"live_cmd": "somecommand arg1"},
        parser={"type": "regex", "search_patterns": []},
        validation_logic={},
    )


def _run(monkeypatch, success, output):
    engine = RulesEngine()
    # The availability pre-check must pass; only the real execution fails
    monkeypatch.setattr(engine, "_check_command_available", lambda *a, **k: (True, ""))
    monkeypatch.setattr(engine, "_execute_command", lambda *a, **k: (success, output))
    return engine._run_check_on_node_impl(_rule(), "node1", "ssh")


def test_failed_command_with_output_keeps_output(monkeypatch):
    result = _run(monkeypatch, False, "connection refused")
    assert result.status == CheckStatus.ERROR
    assert "connection refused" in result.message


def test_failed_command_with_empty_output_gives_hint(monkeypatch):
    result = _run(monkeypatch, False, "")
    assert result.status == CheckStatus.ERROR
    assert not result.message.rstrip().endswith(":"), (
        "the message must not end in a bare colon with no detail"
    )
    assert "no output" in result.message.lower()


def test_failed_command_with_whitespace_output_gives_hint(monkeypatch):
    result = _run(monkeypatch, False, "  \n")
    assert result.status == CheckStatus.ERROR
    assert "no output" in result.message.lower()
