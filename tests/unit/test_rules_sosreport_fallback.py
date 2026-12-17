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

# Module under review (test map: tests/unit/test_rules_module_map.py)
MODULE_UNDER_TEST = "sap_cluster_checks.rules.sosreport"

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


# --------------------------------------------------------------------------
# Sosreport read/run edge paths (coverage round 4): the machinery behind
# _collect_from_sosreport, pinned directly
# --------------------------------------------------------------------------


def _make_node_sos(tmp_path, node="node1", with_etc=True):
    sos = tmp_path / f"sosreport-{node}-12345"
    sos.mkdir(parents=True, exist_ok=True)
    if with_etc:
        (sos / "etc").mkdir(exist_ok=True)
    return sos


class TestSosreportDirResolution:
    def test_missing_base_dir_is_none(self, tmp_path):
        engine = RulesEngine()
        assert engine._sosreport_dir_for_node(tmp_path / "missing", "node1") is None


class TestRunSosCmd:
    def _engine(self):
        return RulesEngine()

    def test_tool_missing_locally_fails_cleanly(self, tmp_path):
        ok, out = self._engine()._run_sos_cmd(
            "definitely-not-a-tool-xyz {file}", "some/file", "node1", str(tmp_path)
        )
        assert not ok
        assert "not found locally" in out

    def test_node_without_report_dir_fails_cleanly(self, tmp_path):
        # base exists but holds no report for the node
        (tmp_path / "sosreport-othernode").mkdir()
        ok, out = self._engine()._run_sos_cmd("cat {file}", "some/file", "node1", str(tmp_path))
        assert not ok
        assert "No sosreport directory for node 'node1'" in out

    def test_glob_pattern_without_matches_fails_cleanly(self, tmp_path):
        _make_node_sos(tmp_path)
        ok, out = self._engine()._run_sos_cmd(
            "cat {file}", "sos_commands/*/*.cfg", "node1", str(tmp_path)
        )
        assert not ok
        assert "No files matching pattern" in out

    def test_missing_file_fails_cleanly(self, tmp_path):
        _make_node_sos(tmp_path)
        ok, out = self._engine()._run_sos_cmd(
            "cat {file}", "sos_commands/not/there.txt", "node1", str(tmp_path)
        )
        assert not ok
        assert "File not found" in out

    def test_glob_match_runs_the_command(self, tmp_path):
        sos = _make_node_sos(tmp_path)
        target = sos / "sos_commands" / "x"
        target.mkdir(parents=True)
        (target / "data.cfg").write_text("cib content")
        ok, out = self._engine()._run_sos_cmd(
            "cat {file}", "sos_commands/x/*.cfg", "node1", str(tmp_path)
        )
        assert ok
        assert out.strip() == "cib content"

    def test_executor_exception_is_a_clean_failure(self, tmp_path, monkeypatch):
        sos = _make_node_sos(tmp_path)
        target = sos / "sos_commands" / "x"
        target.mkdir(parents=True)
        (target / "data.txt").write_text("data")

        def boom(cmd, timeout=None):
            raise RuntimeError("local shell exploded")

        monkeypatch.setattr("sap_cluster_checks.executor.run_local_shell", boom)
        ok, out = self._engine()._run_sos_cmd(
            "cat {file}", "sos_commands/x/data.txt", "node1", str(tmp_path)
        )
        assert not ok
        assert "local shell exploded" in out


class TestReadSosreport:
    def _engine(self):
        return RulesEngine()

    def test_glob_match_reads_first_file(self, tmp_path):
        sos = _make_node_sos(tmp_path)
        target = sos / "sos_commands" / "x"
        target.mkdir(parents=True)
        (target / "a.txt").write_text("first")
        ok, out = self._engine()._read_sosreport("sos_commands/x/*.txt", "node1", str(tmp_path))
        assert ok
        assert out == "first"

    def test_glob_without_matches_fails_cleanly(self, tmp_path):
        _make_node_sos(tmp_path)
        ok, out = self._engine()._read_sosreport("sos_commands/x/*.txt", "node1", str(tmp_path))
        assert not ok
        assert "No files matching pattern" in out

    def test_unreadable_glob_match_is_a_clean_failure(self, tmp_path):
        sos = _make_node_sos(tmp_path)
        target = sos / "sos_commands" / "x"
        target.mkdir(parents=True)
        secret = target / "a.txt"
        secret.write_text("data")
        secret.chmod(0o000)
        ok, out = self._engine()._read_sosreport("sos_commands/x/*.txt", "node1", str(tmp_path))
        assert not ok

    def test_unreadable_plain_file_is_a_clean_failure(self, tmp_path):
        sos = _make_node_sos(tmp_path)
        target = sos / "sos_commands" / "x"
        target.mkdir(parents=True)
        secret = target / "a.txt"
        secret.write_text("data")
        secret.chmod(0o000)
        ok, out = self._engine()._read_sosreport("sos_commands/x/a.txt", "node1", str(tmp_path))
        assert not ok

    def test_missing_plain_file_is_data_not_collected(self, tmp_path):
        _make_node_sos(tmp_path)
        ok, out = self._engine()._read_sosreport("sos_commands/x/a.txt", "node1", str(tmp_path))
        assert not ok
        assert "File not found" in out


class TestCollectFromSosreport:
    """The sos_path -> sos_cmd -> alternates chain of one rule."""

    def _rule(self, **source_defs):
        from sap_cluster_checks.rules.engine import RuleDefinition

        defaults = {
            "sos_path": None,
            "sos_path_alternates": [],
            "sos_cmd": None,
            "sos_cmd_file": None,
        }
        defaults.update(source_defs)
        return RuleDefinition(
            check_id="CHK_X", description="d", severity="WARNING", source_definitions=defaults
        )

    def test_sos_cmd_fallback_marks_used_cib_xml(self, tmp_path):
        # sos_path defined but its file is missing -> pcs -f cib.xml
        # fallback runs and IS a true fallback (used_cib_xml)
        sos = _make_node_sos(tmp_path)
        cib = sos / "var" / "lib" / "pacemaker" / "cib"
        cib.mkdir(parents=True)
        (cib / "cib.xml").write_text("<cib/>")

        engine = RulesEngine()
        rule = self._rule(
            sos_path="sos_commands/cluster/nothing",
            sos_cmd="cat {file}",
            sos_cmd_file="var/lib/pacemaker/cib/cib.xml",
        )
        ok, out = engine._collect_from_sosreport(rule, "node1", str(tmp_path))

        assert ok
        assert out.strip() == "<cib/>"
        assert engine._used_cib_xml is True, "sos_path existed and failed: true fallback"

    def test_sos_cmd_primary_source_does_not_mark_cib(self, tmp_path):
        # no sos_path at all: sos_cmd is the primary source by design
        sos = _make_node_sos(tmp_path)
        cib = sos / "var" / "lib" / "pacemaker" / "cib"
        cib.mkdir(parents=True)
        (cib / "cib.xml").write_text("<cib/>")

        engine = RulesEngine()
        rule = self._rule(
            sos_cmd="cat {file}",
            sos_cmd_file="var/lib/pacemaker/cib/cib.xml",
        )
        ok, out = engine._collect_from_sosreport(rule, "node1", str(tmp_path))

        assert ok
        assert out.strip() == "<cib/>"
        assert engine._used_cib_xml is False

    def test_alternates_are_the_last_resort(self, tmp_path):
        sos = _make_node_sos(tmp_path)
        target = sos / "sos_commands" / "x"
        target.mkdir(parents=True)
        (target / "alternate.txt").write_text("alternate data")

        engine = RulesEngine()
        rule = self._rule(
            sos_path="sos_commands/x/primary.txt",
            sos_path_alternates=["sos_commands/x/alternate.txt"],
        )
        ok, out = engine._collect_from_sosreport(rule, "node1", str(tmp_path))

        assert ok
        assert out == "alternate data"

    def test_try_sosreport_fallback_rejects_error_output(self, tmp_path):
        # archive content starting with 'Error:' is a pcs error message,
        # not usable check data
        sos = _make_node_sos(tmp_path)
        target = sos / "sos_commands" / "x"
        target.mkdir(parents=True)
        (target / "out.txt").write_text("Error: cluster is not running")

        engine = RulesEngine()
        rule = self._rule(sos_path="sos_commands/x/out.txt")
        assert engine._try_sosreport_fallback(rule, "node1", str(tmp_path)) is None

    def test_try_sosreport_fallback_without_base_is_none(self):
        engine = RulesEngine()
        rule = self._rule(sos_path="whatever")
        assert engine._try_sosreport_fallback(rule, "node1", None) is None


class TestFallbackProvenanceAnnotation:
    """_run_check_on_node annotates results whose data came from the
    live-to-archive fallback."""

    def test_fallback_annotation_fills_missing_details(self, monkeypatch):
        from sap_cluster_checks.rules.engine import (
            CheckResult,
            RuleDefinition,
            Severity,
        )

        engine = RulesEngine()
        rule = RuleDefinition(check_id="CHK_X", description="d", severity="WARNING")

        def fake_impl(rule, node, method, user=None, sos_base=None):
            engine._tl.used_sosreport_fallback = True
            return CheckResult(
                check_id="CHK_X",
                description="d",
                status=CheckStatus.SKIPPED,
                severity=Severity.WARNING,
                message="",
            )

        monkeypatch.setattr(engine, "_run_check_on_node_impl", fake_impl)
        result = engine._run_check_on_node(rule, "node1", "ssh")

        assert result.details == {"data_source": "sosreport-fallback"}
        assert "data from SOSreport" in result.message


class TestF5EmptyCaptureIsNotData:
    """F5 (external audit 2026-12-16): an existing-but-empty capture file
    is a truncated capture, not data. The chain used to hand "" to the
    parser, so every regex matched nothing and every absence check
    passed vacuously - a truncated crm_mon capture reported 'no failed
    resource actions' on a node that may be full of failures."""

    def test_read_sosreport_rejects_empty_file(self, tmp_path):
        engine, rule = _quorum_engine_and_rule()
        sos = _sos_base_with_quorum(tmp_path)
        capture = sos / "sos_commands" / "corosync" / "corosync-quorumtool_-s"
        capture.write_text("   \n\n  ")
        success, output = engine._read_sosreport(
            "sos_commands/corosync/corosync-quorumtool_-s", "node1", str(sos)
        )
        assert success is False
        assert "File is empty" in output

    def test_empty_capture_skips_data_not_available(self, tmp_path):
        """Offline mode: the empty capture must fall through to the
        'Data not available in SOSreport' SKIPPED, not produce a
        verdict from nothing."""
        engine, rule = _quorum_engine_and_rule()
        sos = _sos_base_with_quorum(tmp_path)
        (sos / "sos_commands" / "corosync" / "corosync-quorumtool_-s").write_text("")

        nodes = {"node1": {"preferred_method": "sosreport", "sosreport_path": str(sos)}}
        results = engine.run_check(rule, nodes)

        assert results[0].status == CheckStatus.SKIPPED, (
            "an empty capture is 'data not available', never a verdict"
        )
        assert "Data not available in SOSreport" in results[0].message

    def test_empty_capture_falls_through_to_alternates(self, tmp_path):
        """An empty primary capture advances the chain - a usable
        alternate still wins."""
        engine, rule = _quorum_engine_and_rule()
        sos = _sos_base_with_quorum(tmp_path)
        (sos / "sos_commands" / "corosync" / "corosync-quorumtool_-s").write_text("")
        # CHK_CLUSTER_QUORUM has no alternates; emulate one on the rule
        rule.source_definitions["sos_path_alternates"] = [
            "sos_commands/corosync/corosync-quorumtool_-s.alt"
        ]
        (sos / "sos_commands" / "corosync" / "corosync-quorumtool_-s.alt").write_text(
            QUORUMTOOL_OUTPUT
        )

        nodes = {"node1": {"preferred_method": "sosreport", "sosreport_path": str(sos)}}
        results = engine.run_check(rule, nodes)

        assert results[0].status == CheckStatus.PASSED, (
            "the chain must advance past the empty capture to the alternate"
        )


class TestR7ReadSosreportGuards:
    def test_implausible_node_name_is_rejected(self, tmp_path):
        """R-7: the node name feeds the path join without the S4 check."""
        from sap_cluster_checks.rules.engine import RulesEngine

        ok, msg = RulesEngine()._read_sosreport("etc/hostname", "bad; node", str(tmp_path))
        assert ok is False
        assert "Implausible node" in msg

    def test_file_over_the_cap_fails(self, tmp_path, monkeypatch):
        """R-7: unbounded read on untrusted archive files - a crafted
        file must not be read in full."""
        import sap_cluster_checks.rules.sosreport as som

        big = tmp_path / "big"
        big.write_text("x" * 128)
        monkeypatch.setattr(som, "MAX_SOS_READ", 64)
        ok, msg = som._read_capped(big)
        assert ok is False
        assert "read cap" in msg

    def test_empty_file_still_fails_like_missing(self, tmp_path):
        from sap_cluster_checks.rules.sosreport import _read_capped

        empty = tmp_path / "empty"
        empty.write_text("")
        ok, msg = _read_capped(empty)
        assert ok is False and "empty" in msg
