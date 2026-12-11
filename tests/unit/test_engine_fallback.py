"""Engine execution improvements ported from sap_hana_healthcheck (Stage 2
of the consolidation): per-check live-to-archive fallback with honest
provenance, deterministic data-source summary under parallel rules, and
ERROR results for raising rules instead of silent drops."""

import contextlib
import io

from sap_cluster_checks.rules.engine import (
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


# --------------------------------------------------------------------------
# CHK_CLUSTER_READY offline replay (C6 regression, review round 2)
# --------------------------------------------------------------------------

CRM_MON_HEALTHY = """Cluster Summary:
  * Stack: corosync
  * Current DC: node1 (version 2.1.7-5.el9) - partition with quorum
  * 2 nodes configured
  * 5 resource instances configured

Full List of Resources:
  * rsc_ip	(ocf::heartbeat:IPaddr2):	 Started node1
"""


def _ready_rule():
    with contextlib.redirect_stdout(io.StringIO()):
        engine = RulesEngine()
        engine.load_rules()
    rule = next(r for r in engine.rules if r.check_id == "CHK_CLUSTER_READY")
    return engine, rule


def test_cluster_ready_offline_without_age_marker_passes(tmp_path):
    """pacemaker_age_seconds= is emitted only by the live command; the
    crm_mon sosreport file never contains it. Plain gt failed closed
    on None (operators.py) and match_mode: all FAILED the check on
    every offline analysis - gt_if_exists stays green instead."""
    engine, rule = _ready_rule()

    sos = tmp_path / "sosreport-node1"
    (sos / "sos_commands" / "pacemaker").mkdir(parents=True)
    (sos / "etc").mkdir()
    (sos / "sos_commands" / "pacemaker" / "crm_mon_-1").write_text(CRM_MON_HEALTHY)

    result = engine._run_check_on_node(rule, "node1", method="sosreport", sos_base=str(sos))

    assert result.status == CheckStatus.PASSED


def test_cluster_ready_with_recent_age_marker_still_warns(tmp_path):
    """When the age IS present (live path), a young pacemaker still
    fails the expectation - the *_if_exists variant does not weaken
    the supported case."""
    engine, rule = _ready_rule()

    sos = tmp_path / "sosreport-node1"
    (sos / "sos_commands" / "pacemaker").mkdir(parents=True)
    (sos / "etc").mkdir()
    (sos / "sos_commands" / "pacemaker" / "crm_mon_-1").write_text(
        "pacemaker_age_seconds=120\n" + CRM_MON_HEALTHY
    )

    result = engine._run_check_on_node(rule, "node1", method="sosreport", sos_base=str(sos))

    assert result.status == CheckStatus.FAILED
    assert "less than 5 minutes" in result.message


def test_sosreport_node_without_archive_skips_not_runs_locally(tmp_path, monkeypatch):
    """C26 (Review Round 2): a node whose preferred method is sosreport
    but has no archive (no sosreport_path and no sosreport_directory)
    must SKIP. The old dispatch fell through to the live branch, and for
    method='sosreport' _execute_command matches none of the ssh/ansible
    branches and runs the live command LOCALLY on the admin machine -
    reporting the workstation's data as the node's check result."""
    engine, rule = _quorum_engine_and_rule()

    calls = []

    def fake_exec(cmd, node, method, user=None):
        calls.append(cmd)
        # Simulated LOCAL execution result - plausible but from the wrong
        # machine entirely
        return True, QUORUMTOOL_OUTPUT

    monkeypatch.setattr(engine, "_execute_command", fake_exec)

    nodes = {"node1": {"preferred_method": "sosreport"}}
    results = engine.run_check(rule, nodes)

    assert results[0].status == CheckStatus.SKIPPED, (
        "sosreport-mode without an archive must be SKIPPED, not executed"
    )
    assert calls == [], "the live command must never run on the admin machine"


def test_sosreport_base_without_nodes_report_is_skipped(tmp_path, monkeypatch):
    """C7 fallout: the archive base exists but holds no report for this
    node after token-boundary matching - data simply was not collected
    for that node, which is a SKIPPED (like a missing file), not an
    ERROR."""
    engine, rule = _quorum_engine_and_rule()
    # base exists and holds a sosreport - but for a DIFFERENT node
    base = tmp_path / "reports"
    base.mkdir()
    other = base / "sosreport-othernode-prod-2026-12-11-zzzzzz"
    (other / "etc").mkdir(parents=True)
    monkeypatch.setattr(
        engine,
        "_execute_command",
        lambda cmd, node, method, user=None: (_ for _ in ()).throw(
            AssertionError("live command must not run for a sosreport node")
        ),
    )

    result = engine._run_check_on_node(rule, "node1", method="sosreport", sos_base=str(base))

    assert result.status == CheckStatus.SKIPPED, (
        "'No sosreport directory for node' means data was never captured "
        "for this node - same class as a missing file in the report"
    )
    assert "SOSreport" in result.message
