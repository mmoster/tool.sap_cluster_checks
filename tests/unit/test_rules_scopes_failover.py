"""Cluster-scope failover on SKIPPED/ERROR (C8, Review Round 2).

Cluster-scope checks run on ONE node ('first accessible node'), but the
first node's SKIPPED/ERROR is not a cluster verdict: sosreport-mode
nodes can individually lack the archive, and a live collection can fail
on one host while its peer answers fine. The engine used to return the
first node's result unconditionally - only the CHK_CLUSTER_TYPE-specific
cluster_retry_if ever continued. Now a degraded result fails over to
the next node; only when every node is degraded does the first degraded
result report (never a wrong 'no accessible node' skip).
"""

import contextlib
import io

from sap_cluster_checks.rules.engine import (
    CheckStatus,
    RulesEngine,
)

# T8/T10 (review round 2): sibling import via the pyproject pythonpath -
# the old sys.path.insert hack was never needed
from test_rules_sosreport_fallback import QUORUMTOOL_OUTPUT  # real captured shape

# Module under review (test map: tests/unit/test_rules_module_map.py)
MODULE_UNDER_TEST = "sap_cluster_checks.rules.scopes"


def _engine_and_rule():
    with contextlib.redirect_stdout(io.StringIO()):
        engine = RulesEngine()
        engine.load_rules()
    rule = next(r for r in engine.rules if r.check_id == "CHK_CLUSTER_QUORUM")
    assert rule.validation_logic.get("scope") == "cluster"
    return engine, rule


def _nodes(*names):
    return {n: {"preferred_method": "ssh", "ssh_user": "root"} for n in names}


def test_error_on_first_node_fails_over_to_next(monkeypatch):
    engine, rule = _engine_and_rule()
    monkeypatch.setattr(engine, "_check_command_available", lambda *a, **kw: (True, "OK", []))

    def flaky_exec(cmd, node, method, user=None):
        if node == "node1":
            return False, "SSH connection refused"
        return True, QUORUMTOOL_OUTPUT

    monkeypatch.setattr(engine, "_execute_command", flaky_exec)
    monkeypatch.setattr(engine, "_try_sosreport_fallback", lambda *a, **kw: None)

    results = engine.run_check(rule, _nodes("node1", "node2"))

    assert len(results) == 1
    assert results[0].status == CheckStatus.PASSED, (
        "an ERROR on the first node must fail over to the next node - "
        "the cluster's quorum state is answerable on any node"
    )
    assert results[0].node == "node2 (cluster)"


def test_skipped_on_first_node_fails_over_to_next(monkeypatch):
    """Sosreport mode: node1 has no archive (SKIPPED per C26), node2 has
    one - the cluster check must still produce a verdict from node2."""
    import tempfile

    from pathlib import Path as P

    engine, rule = _engine_and_rule()
    with tempfile.TemporaryDirectory() as tmp:
        sos = P(tmp) / "sosreport-node2-prod-2026-12-11-zzzzzz"
        (sos / "sos_commands" / "corosync").mkdir(parents=True)
        (sos / "etc").mkdir()
        (sos / "sos_commands" / "corosync" / "corosync-quorumtool_-s").write_text(QUORUMTOOL_OUTPUT)
        nodes = {
            "node1": {"preferred_method": "sosreport"},
            "node2": {"preferred_method": "sosreport", "sosreport_path": str(P(tmp))},
        }

        results = engine.run_check(rule, nodes)

    assert len(results) == 1
    assert results[0].status == CheckStatus.PASSED, (
        "node1 without an archive is SKIPPED (C26); the cluster check "
        "must fail over to node2's archive"
    )
    assert results[0].node == "node2 (cluster)"


def test_all_nodes_degraded_returns_first_degraded_result(monkeypatch):
    """No node can answer: report the first node's actual ERROR - not a
    misleading 'No accessible node' skip that hides the failure."""
    engine, rule = _engine_and_rule()
    monkeypatch.setattr(engine, "_check_command_available", lambda *a, **kw: (True, "OK", []))
    monkeypatch.setattr(
        engine,
        "_execute_command",
        lambda cmd, node, method, user=None: (False, "SSH connection refused"),
    )
    monkeypatch.setattr(engine, "_try_sosreport_fallback", lambda *a, **kw: None)

    results = engine.run_check(rule, _nodes("node1", "node2"))

    assert len(results) == 1
    assert results[0].status == CheckStatus.ERROR
    assert results[0].node == "node1 (cluster)", "first degraded node reports"


def test_cluster_retry_if_still_continues(monkeypatch):
    """Regression pin: CHK_CLUSTER_TYPE's retry-on-marker (cluster_retry_if:
    try the next node when the current one's parsed data marks it unusable,
    e.g. hdbnsutil on a majority maker) keeps working with the new
    failover."""
    engine, rule = _engine_and_rule()
    # No retry key on QUORUM; emulate one on the rule for the pin
    rule.validation_logic = dict(rule.validation_logic)
    rule.validation_logic["cluster_retry_if"] = "quorate"

    monkeypatch.setattr(engine, "_check_command_available", lambda *a, **kw: (True, "OK", []))

    def exec_by_node(cmd, node, method, user=None):
        # node1: retry key present ('Quorate: No') -> engine must continue
        if node == "node1":
            return True, QUORUMTOOL_OUTPUT.replace("Quorate:    Yes", "Quorate:   No")
        return True, QUORUMTOOL_OUTPUT

    monkeypatch.setattr(engine, "_execute_command", exec_by_node)

    results = engine.run_check(rule, _nodes("node1", "node2"))

    assert len(results) == 1
    assert results[0].node == "node2 (cluster)", (
        "retry_key continuation must carry into the pass/fail verdict from the retried node"
    )


def test_cluster_retry_if_cannot_swallow_a_failed_verdict(monkeypatch):
    """F13 (external audit 2026-12-16): a FAILED result carrying the
    retry marker must be RETURNED, never parked as a fallback that a
    later node's PASSED silently replaces. Latent today (only
    CHK_CLUSTER_TYPE uses the key and always passes) - this pin keeps
    the next rule author from loading the gun."""
    engine, rule = _engine_and_rule()
    rule.validation_logic = dict(rule.validation_logic)
    rule.validation_logic["cluster_retry_if"] = "quorate"

    monkeypatch.setattr(engine, "_check_command_available", lambda *a, **kw: (True, "OK", []))

    def exec_by_node(cmd, node, method, user=None):
        # node1: the retry key is PRESENT ('partition with quorum' feeds
        # the crm_mon grep line) AND the verdict is FAILED (the explicit
        # 'Quorate: No' line trips not_quorate) in one result
        if node == "node1":
            return True, "* partition with quorum\nQuorate:   No"
        return True, QUORUMTOOL_OUTPUT

    monkeypatch.setattr(engine, "_execute_command", exec_by_node)
    monkeypatch.setattr(engine, "_try_sosreport_fallback", lambda *a, **kw: None)

    results = engine.run_check(rule, _nodes("node1", "node2"))

    assert len(results) == 1
    assert results[0].status == CheckStatus.FAILED, (
        "a FAILED verdict with the retry marker present must be returned, "
        "not deferred past a healthy peer"
    )
    assert results[0].node == "node1 (cluster)"
