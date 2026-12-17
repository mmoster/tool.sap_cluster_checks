#!/usr/bin/env python3
"""Shell-hardening tests: no filesystem-derived value reaches a shell string.

The remaining subprocess calls with shell=True (cib_parser, config_extractor)
ran pcs with the cib path interpolated into a shell string, and the engine
substituted sosreport file paths into local shell commands. Paths derive
from sosreport archive/extraction names - untrusted filesystem input.
"""

import sap_cluster_checks.lib.cib_parser as cib_parser_mod  # noqa: E402
import sap_cluster_checks.executor as executor_mod  # noqa: E402
from sap_cluster_checks.lib.cib_parser import CIBParser  # noqa: E402
from sap_cluster_checks.lib.config_extractor import ConfigExtractor  # noqa: E402
from sap_cluster_checks.rules.engine import RulesEngine  # noqa: E402


class _FakeResult:
    def __init__(self, returncode=0, stdout=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = ""


# --- cib_parser._run_pcs: argv list, no shell ---


def test_cib_parser_run_pcs_builds_argv_list(tmp_path, monkeypatch):
    # cib path with shell metacharacters (as a malicious sosreport name
    # could produce) must land as ONE argv element, never a shell string
    cib = tmp_path / "sosreport-x;touch-pwned" / "cib.xml"
    cib.parent.mkdir()
    cib.write_text("<cib/>")
    parser = CIBParser(str(cib))
    parser._pcs_available = True  # workstation has no pcs

    captured = {}

    def fake_run(argv, timeout=None):
        captured["argv"] = argv
        captured["kwargs"] = {"timeout": timeout}
        return True, "ok"

    # S-5: the local pcs calls run through executor.run_local
    monkeypatch.setattr(cib_parser_mod._executor_mod, "run_local", fake_run)
    success, output = parser._run_pcs("resource config")
    assert success and output == "ok"
    assert captured["argv"] == ["pcs", "-f", str(cib), "resource", "config"]
    assert captured["kwargs"].get("shell") is not True


# --- config_extractor ssh paths: through the unified executor ---


def test_config_extractor_from_running_cluster_uses_executor(monkeypatch):
    captured = {}

    def fake_run_ssh(host, cmd, user="root", **kwargs):
        captured.update(host=host, cmd=cmd, user=user)
        return True, "Cluster Name: t"

    monkeypatch.setattr(executor_mod, "run_ssh", fake_run_ssh)
    extractor = ConfigExtractor.from_running_cluster("hana-03", user="root")
    assert extractor is not None
    assert captured == {"host": "hana-03", "cmd": "pcs config", "user": "root"}


def test_config_extractor_from_ssh_offline_quotes_remote_path(monkeypatch):
    captured = {}

    def fake_run_ssh(host, cmd, user="root", **kwargs):
        captured.update(host=host, cmd=cmd, user=user)
        return True, "Cluster Name: t"

    monkeypatch.setattr(executor_mod, "run_ssh", fake_run_ssh)
    extractor = ConfigExtractor.from_ssh_offline("hana-03", cib_path="/var/tmp/my cib.xml")
    assert extractor is not None
    assert captured["host"] == "hana-03"
    # The remote path is quoted inside the remote command string
    assert "'/var/tmp/my cib.xml'" in captured["cmd"]
    assert captured["cmd"].startswith("pcs -f ") and captured["cmd"].endswith(" config")


# --- engine._run_sos_cmd: {file} substitution is quoted ---


def test_engine_sos_cmd_quotes_substituted_path(tmp_path, monkeypatch):
    base = tmp_path / "sos report node1"
    (base / "node1").mkdir(parents=True)
    (base / "node1" / "cib.xml").write_text("<cib/>")

    engine = RulesEngine()
    captured = {}

    def fake_shell(cmd, timeout=None):
        captured["cmd"] = cmd
        return True, "ok"

    monkeypatch.setattr(executor_mod, "run_local_shell", fake_shell)
    ok, _ = engine._run_sos_cmd("cat {file}", "cib.xml", "node1", str(base))
    assert ok
    # The substituted path must be shell-quoted (space in directory name)
    assert captured["cmd"].startswith("cat ")
    substituted = captured["cmd"][4:]
    assert substituted.startswith("'") and substituted.endswith("'")
    assert "sos report node1" in substituted


def test_engine_sos_cmd_clean_path_unchanged(tmp_path, monkeypatch):
    base = tmp_path / "sosreport-node1"
    (base / "node1").mkdir(parents=True)
    (base / "node1" / "cib.xml").write_text("<cib/>")

    engine = RulesEngine()
    captured = {}

    def fake_shell(cmd, timeout=None):
        captured["cmd"] = cmd
        return True, "ok"

    monkeypatch.setattr(executor_mod, "run_local_shell", fake_shell)
    ok, _ = engine._run_sos_cmd("cat {file}", "cib.xml", "node1", str(base))
    assert ok
    # Clean paths need no quotes - command stays readable
    assert captured["cmd"] == f"cat {base}/node1/cib.xml"


def test_engine_sos_cmd_neutralizes_shell_metacharacters_in_paths(tmp_path, monkeypatch):
    """Regression (automated security review after v3.0.0): sosreport
    member names may legally contain shell metacharacters -
    validate_sosreport_archive rejects path traversal, not '$(...)'
    style names, and 'x$(touch X)/cib.xml' is a valid Linux path. The
    glob-resolved {file} path flows into a local shell string, so the
    payload must be inert: shlex.quote wraps the whole path and the
    command substitution never executes."""
    import os
    import shlex

    # Slash-free payload (real injections use $(id) style); a slash in
    # the name would nest directories and change the glob depth
    marker = tmp_path / "pwned"
    payload = "x$(touch pwned)"
    base = tmp_path / "sosreport-node1"
    hostile = base / "node1" / "crm_report" / payload
    hostile.mkdir(parents=True)
    (hostile / "cib.xml").write_text("<cib/>\n")

    engine = RulesEngine()

    # 1. Quoting proof: the command string carries the path shlex-quoted
    captured = {}

    def fake_shell(cmd, timeout=None):
        captured["cmd"] = cmd
        return True, "ok"

    monkeypatch.setattr(executor_mod, "run_local_shell", fake_shell)
    ok, _ = engine._run_sos_cmd("cat {file}", "crm_report/*/cib.xml", "node1", str(base))
    assert ok
    assert shlex.quote(str(hostile / "cib.xml")) in captured["cmd"]

    # 2. Execution proof with the REAL shell (cwd inside tmp_path so a
    #    live payload would write the marker here): the payload does not
    #    run, cat reads the actual file through the quoted path
    monkeypatch.undo()
    cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        ok, output = engine._run_sos_cmd("cat {file}", "crm_report/*/cib.xml", "node1", str(base))
        assert ok and output == "<cib/>\n"
        assert not marker.exists()
    finally:
        os.chdir(cwd)


def test_cib_parser_pcs_lands_in_the_recording_corpus(tmp_path, monkeypatch):
    """S-5 (re-review 2026-12-17): the local 'pcs -f' calls ran through
    a direct subprocess.run - no SAP_HC_RECORD corpus entries (M3's
    known gap). Through executor.run_local they are recorded."""
    import json

    import sap_cluster_checks.lib.cib_parser as cib_parser_mod
    from sap_cluster_checks import executor as ex
    from sap_cluster_checks.lib.cib_parser import CIBParser

    corpus = tmp_path / "corpus.jsonl"
    ex.set_recording_path(str(corpus))

    cib = tmp_path / "cib.xml"
    cib.write_text("<cib/>")
    monkeypatch.setattr(cib_parser_mod.shutil, "which", lambda n: "/usr/sbin/pcs")
    parser = CIBParser(str(cib))
    # the REAL run_local (a missing pcs binary records a failure -
    # presence of the record is what proves the seam)
    parser._run_pcs("resource config")

    ex.set_recording_path(None)
    records = [json.loads(line) for line in corpus.read_text().splitlines()]
    pcs = [r for r in records if r["kind"] == "local" and r["cmd"].startswith("pcs -f")]
    assert pcs, "the pcs -f call is recorded for replay corpora"
    assert pcs[0]["cmd"].startswith(f"pcs -f {cib}")
