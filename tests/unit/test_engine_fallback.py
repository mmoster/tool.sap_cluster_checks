"""Engine execution improvements ported from sap_hana_healthcheck (Stage 2
of the consolidation): per-check live-to-archive fallback with honest
provenance, deterministic data-source summary under parallel rules, and
ERROR results for raising rules instead of silent drops."""

import contextlib
import io

from tool.sap_cluster_checks.rules.engine import (
    CheckStatus,
    RulesEngine,
)

QUORUMTOOL_OUTPUT = """\
Quorum information
------------------
Date:             Wed Dec  2 14:02:56 2026
Quorum provider:  corosync_votequorum
Nodes:            7
Node ID:          3
Ring ID:          1.141
Quorate:          Yes

Votequorum information
----------------------
Expected votes:   7
Highest expected: 7
Total votes:      7
Quorum:           4
Flags:            Quorate
"""


def _quorum_engine_and_rule():
    with contextlib.redirect_stdout(io.StringIO()):
        engine = RulesEngine()
        engine.load_rules()
    rule = next(r for r in engine.rules if r.check_id == "CHK_CLUSTER_QUORUM")
    return engine, rule


def _sos_base_with_quorum(tmp_path):
    sos = tmp_path / "sosreport-node1"
    (sos / "sos_commands" / "corosync").mkdir(parents=True)
    (sos / "etc").mkdir()
    (sos / "sos_commands" / "corosync" / "corosync-quorumtool_-s").write_text(QUORUMTOOL_OUTPUT)
    return sos


def test_live_execution_failure_falls_back_to_sosreport(tmp_path, monkeypatch):
    """Live command fails, node has an archive: the check runs on archive data."""
    engine, rule = _quorum_engine_and_rule()
    sos = _sos_base_with_quorum(tmp_path)

    def fake_exec(cmd, node, method, user=None):
        if cmd.startswith("command -v"):
            return True, "OK"  # preflight passes
        return False, "SSH connection refused"  # the real command fails

    monkeypatch.setattr(engine, "_execute_command", fake_exec)

    result = engine._run_check_on_node(rule, "node1", method="ssh", sos_base=str(sos))

    assert result.status == CheckStatus.PASSED  # archive had quorate data
    assert "data from SOSreport" in result.message
    assert result.details.get("data_source") == "sosreport-fallback"


def test_preflight_failure_falls_back_to_sosreport(tmp_path, monkeypatch):
    """Command not installed on the node, archive present: not SKIPPED."""
    engine, rule = _quorum_engine_and_rule()
    sos = _sos_base_with_quorum(tmp_path)
    monkeypatch.setattr(
        engine,
        "_execute_command",
        lambda cmd, node, method, user=None: (False, "unreachable"),
    )

    result = engine._run_check_on_node(rule, "node1", method="ssh", sos_base=str(sos))

    assert result.status == CheckStatus.PASSED
    assert "data from SOSreport" in result.message


def test_live_failure_without_archive_stays_error(tmp_path, monkeypatch):
    """No archive, live failure: a genuine ERROR, never a silent fallback."""
    engine, rule = _quorum_engine_and_rule()
    monkeypatch.setattr(
        engine,
        "_execute_command",
        lambda cmd, node, method, user=None: (False, "unreachable"),
    )

    result = engine._run_check_on_node(rule, "node1", method="ssh", sos_base=None)

    assert result.status == CheckStatus.ERROR


def test_run_check_delivers_sosreport_path_to_ssh_node(tmp_path, monkeypatch):
    """Regression pin: run_check must hand an SSH-method node's archive to
    _run_check_on_node - without that plumbing the fallback never fires."""
    engine, rule = _quorum_engine_and_rule()
    sos = _sos_base_with_quorum(tmp_path)
    monkeypatch.setattr(
        engine,
        "_execute_command",
        lambda cmd, node, method, user=None: (False, "unreachable"),
    )

    nodes = {
        "node1": {
            "preferred_method": "ssh",
            "ssh_user": "root",
            "sosreport_path": str(sos),
        }
    }
    results = engine.run_check(rule, nodes)

    assert len(results) == 1
    assert results[0].status == CheckStatus.PASSED
    assert "data from SOSreport" in results[0].message


def test_data_source_summary_is_order_independent():
    """Mixed live+archive runs get a deterministic summary: the most live
    method wins regardless of write order, and the mix is disclosed."""
    engine_a = RulesEngine()
    engine_a._record_method("n1", "sosreport")  # fallback first...
    engine_a._record_method("n1", "ssh")  # ...then live
    engine_a._record_method("n2", "ssh")

    engine_b = RulesEngine()
    engine_b._record_method("n1", "ssh")  # opposite write order
    engine_b._record_method("n1", "sosreport")
    engine_b._record_method("n2", "ssh")

    for engine in (engine_a, engine_b):
        info = engine.get_data_source_info()
        assert info["primary_method"] == "ssh"
        assert engine._access_methods_used["n1"] == "ssh"
        assert "SOSreport" in info["description"]  # the mix is disclosed
