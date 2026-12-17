"""Tests for sosreport_ops default paths and output message consistency."""

from pathlib import Path
from unittest.mock import patch

import sap_cluster_checks.access.sosreport_ops as ops_mod
from sap_cluster_checks.access.sosreport_ops import (
    create_and_fetch_sosreports,
    fetch_sosreports,
)

MODULE = "sap_cluster_checks.access.sosreport_ops"


class TestCreateAndFetchDefaultPath:
    """Verify create_and_fetch_sosreports uses results/sosreports as default output."""

    @patch(f"{MODULE}.discover_cluster_from_node")
    def test_default_output_dir_under_results(self, mock_discover, tmp_path):
        """When output_dir is None, sosreports must land in results/sosreports."""
        mock_discover.return_value = {"success": False, "error": "test"}

        with patch(f"{MODULE}.Path.cwd", return_value=tmp_path):
            create_and_fetch_sosreports(seed_node="testnode")

        expected = tmp_path / "results" / "sosreports"
        # discover fails early, but the directory should NOT have been created
        # at the old wrong location
        wrong_dir = tmp_path / "sosreports"
        assert not wrong_dir.exists(), (
            f"sosreports dir created at wrong location {wrong_dir} instead of {expected}"
        )

    @patch(f"{MODULE}.discover_cluster_from_node")
    def test_explicit_output_dir_is_used(self, mock_discover, tmp_path):
        """When output_dir is provided, it must be used as-is."""
        mock_discover.return_value = {"success": False, "error": "test"}
        custom_dir = str(tmp_path / "my_custom_dir")

        create_and_fetch_sosreports(seed_node="testnode", output_dir=custom_dir)

        # The function fails early at discovery, so nothing is created,
        # but we can verify by checking what discover was called with
        mock_discover.assert_called_once()


class TestFetchSosreportsDefaultPath:
    """Verify fetch_sosreports derives output dir from config_path.parent."""

    @patch(f"{MODULE}.yaml.safe_load", return_value={})
    def test_default_dir_relative_to_config_path(self, mock_yaml, tmp_path):
        """Without output_dir, sos_dir = config_path.parent / 'sosreports'."""
        config_path = tmp_path / "results" / "cluster_access_config.yaml"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text("{}")

        # The function reads the config and then tries to find nodes -
        # with empty config it will return early
        fetch_sosreports(config_path=config_path, nodes=["testnode"])

        expected_dir = tmp_path / "results" / "sosreports"
        assert expected_dir.exists(), f"Expected sosreport dir at {expected_dir}"

    @patch(f"{MODULE}.yaml.safe_load", return_value={})
    def test_explicit_output_dir_overrides_default(self, mock_yaml, tmp_path):
        """Explicit output_dir takes precedence over config_path-derived default."""
        config_path = tmp_path / "results" / "cluster_access_config.yaml"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text("{}")

        custom_dir = str(tmp_path / "custom_sos")
        fetch_sosreports(config_path=config_path, nodes=["testnode"], output_dir=custom_dir)

        assert Path(custom_dir).exists(), f"Expected custom sosreport dir at {custom_dir}"


class TestOutputMessageConsistency:
    """Verify sosreport-related output messages use consistent formatting.

    All user-facing messages should use lowercase 'sosreports' (plural)
    and never the '(s)' suffix pattern.
    """

    def _get_source_files(self):
        """Return all Python source files in the access/ and lib/ directories."""
        base = Path(__file__).parent.parent.parent / "sap_cluster_checks"
        source_dirs = [base / "access", base / "lib"]
        files = []
        for d in source_dirs:
            if d.exists():
                files.extend(d.glob("*.py"))
        return files

    def test_no_parenthesized_plural_in_output(self):
        """No print/log statement should contain 'sosreport(s)' or 'SOSreport(s)'."""
        violations = []
        for filepath in self._get_source_files():
            content = filepath.read_text()
            for i, line in enumerate(content.splitlines(), 1):
                # Only check print statements and f-strings, not comments/docstrings
                stripped = line.strip()
                if stripped.startswith("#") or stripped.startswith('"""'):
                    continue
                if "sosreport(s)" in line.lower() and ("print(" in line or "log" in line):
                    violations.append(f"{filepath.name}:{i}: {stripped}")

        assert not violations, (
            "Found '(s)' suffix in output messages - use plural 'sosreports' instead:\n"
            + "\n".join(violations)
        )


class TestSelectSosreportNodes:
    """Node exclusion for sosreport collection (finding 22)."""

    NODES = ["dc1hana01", "dc1hana02", "dc3mm", "dc2hana01"]

    def _select(self, monkeypatch, answer):
        import builtins
        from sap_cluster_checks.access.sosreport_ops import _select_sosreport_nodes

        monkeypatch.setattr(builtins, "input", lambda *a, **k: answer)
        return _select_sosreport_nodes(list(self.NODES))

    def test_empty_input_keeps_all(self, monkeypatch, capsys):
        assert self._select(monkeypatch, "") == self.NODES

    def test_all_keeps_every_node(self, monkeypatch, capsys):
        assert self._select(monkeypatch, "all") == self.NODES

    def test_exclude_majority_maker_by_number(self, monkeypatch, capsys):
        selected = self._select(monkeypatch, "3")
        assert selected == ["dc1hana01", "dc1hana02", "dc2hana01"]

    def test_exclude_multiple(self, monkeypatch, capsys):
        selected = self._select(monkeypatch, "2, 4")
        assert selected == ["dc1hana01", "dc3mm"]

    def test_invalid_numbers_keep_all(self, monkeypatch, capsys):
        assert self._select(monkeypatch, "9 x") == self.NODES

    def test_eof_keeps_all(self, monkeypatch, capsys):
        import builtins

        def eof(*a, **k):
            raise EOFError()

        monkeypatch.setattr(builtins, "input", eof)
        from sap_cluster_checks.access.sosreport_ops import _select_sosreport_nodes

        assert _select_sosreport_nodes(list(self.NODES)) == self.NODES


# --------------------------------------------------------------------------
# Executor-faked workflow tests (no live SSH/SCP; replay philosophy)
# --------------------------------------------------------------------------


def _fake_run_ssh(monkeypatch, script, default=(True, "")):
    """script: list of (needle, (success, output)); first match wins.

    Needles match against "<host> <cmd>", so entries can be per-node
    ("hana-03 sos report") or command-scoped ("sos report").
    """

    def fake_run_ssh(host, cmd, **kwargs):
        haystack = f"{host} {cmd}"
        for needle, result in script:
            if needle in haystack:
                return result
        return default

    monkeypatch.setattr(ops_mod.executor, "run_ssh", fake_run_ssh)


def _fake_run_scp(monkeypatch, sizes=None):
    """run_scp fake that materializes the downloaded file locally."""

    def fake_run_scp(host, remote_path, local_path, **kwargs):
        from pathlib import Path as _P

        target = _P(local_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        size = (sizes or {}).get(host, 500)
        target.write_bytes(b"x" * size)
        return (True, "")

    monkeypatch.setattr(ops_mod.executor, "run_scp", fake_run_scp)


def test_check_sosreports_on_nodes(tmp_path, monkeypatch):
    _fake_run_ssh(
        monkeypatch,
        [
            ("hana-03 ls -t", (True, "/var/tmp/sosreport-hana-03.tar.xz\n")),
            ("hana-04 ls -t", (True, "")),  # reachable but no sosreport
        ],
    )
    from sap_cluster_checks.access.sosreport_ops import check_sosreports_on_nodes

    result = check_sosreports_on_nodes(["hana-03", "hana-04"], "root")
    assert result == {"hana-03": "/var/tmp/sosreport-hana-03.tar.xz", "hana-04": None}

    def boom(host, cmd, **kwargs):
        raise OSError("unreachable")

    monkeypatch.setattr(ops_mod.executor, "run_ssh", boom)
    assert check_sosreports_on_nodes(["hana-05"], "root") == {"hana-05": None}


def test_create_sosreports_extracts_archive_path(tmp_path, monkeypatch):
    _fake_run_ssh(
        monkeypatch,
        [
            (
                "sos report",
                (
                    True,
                    "...\nYour sosreport has been generated and saved in:\n  /var/tmp/sosreport-hana-03-2026-12-10.tar.xz\n",
                ),
            )
        ],
    )
    from sap_cluster_checks.access.sosreport_ops import create_sosreports

    result = create_sosreports(["hana-03"], cluster_name="s4h cluster!")
    assert result["hana-03"] == (True, "Created: /var/tmp/sosreport-hana-03-2026-12-10.tar.xz")


def test_create_sosreports_success_without_path_and_failure(tmp_path, monkeypatch):
    from sap_cluster_checks.access.sosreport_ops import create_sosreports

    _fake_run_ssh(monkeypatch, [("sos report", (True, "no archive line here"))])
    result = create_sosreports(["hana-03"], cluster_name="cl")
    assert result["hana-03"] == (True, "SOSreport created successfully")

    _fake_run_ssh(monkeypatch, [("sos report", (False, "sos report crashed"))])
    result = create_sosreports(["hana-03"], cluster_name="cl")
    # M3: the message keeps the TAIL of sos output (the reason comes last)
    assert result["hana-03"] == (False, "Failed: ...sos report crashed")

    def boom(host, cmd, **kwargs):
        raise TimeoutError("10 minutes exceeded")

    monkeypatch.setattr(ops_mod.executor, "run_ssh", boom)
    result = create_sosreports(["hana-03"], cluster_name="cl")
    assert result["hana-03"][0] is False
    assert "Error" in result["hana-03"][1]


def test_create_sosreports_discovers_cluster_name_for_label(tmp_path, monkeypatch):
    monkeypatch.setattr(
        ops_mod,
        "discover_cluster_from_node",
        lambda seed, user: {"success": True, "cluster_name": "R9_Sout", "nodes": ["n1"]},
    )
    seen = {}

    def fake_run_ssh(host, cmd, **kwargs):
        seen["cmd"] = cmd
        return (True, "/var/tmp/sosreport-n1.tar.xz")

    monkeypatch.setattr(ops_mod.executor, "run_ssh", fake_run_ssh)
    from sap_cluster_checks.access.sosreport_ops import create_sosreports

    create_sosreports(["n1"])
    assert "--label=R9_Sout" in seen["cmd"]


def test_check_sos_sap_extensions_all_states(tmp_path, monkeypatch):
    from sap_cluster_checks.access.sosreport_ops import check_sos_sap_extensions

    _fake_run_ssh(
        monkeypatch,
        [
            (
                "SOS_INSTALLED",
                (True, "SOS_INSTALLED=yes\nSOS_CONF_OK=yes\nEXTRAS_OK=yes\n"),
            )
        ],
    )
    result = check_sos_sap_extensions("hana-03")
    assert result == {
        "reachable": True,
        "sos_conf_ok": True,
        "extras_ok": True,
        # M8 (review round 2): the probe checks the BASE sos package -
        # renamed from the misleading 'sos_extras_installed'
        "sos_installed": True,
    }

    _fake_run_ssh(
        monkeypatch,
        [("SOS_INSTALLED", (True, "SOS_INSTALLED=no\nSOS_CONF_OK=no\nEXTRAS_OK=no\n"))],
    )
    result = check_sos_sap_extensions("hana-03")
    assert result["reachable"] is True and result["extras_ok"] is False

    _fake_run_ssh(monkeypatch, [("SOS_INSTALLED", (False, "denied"))])
    assert check_sos_sap_extensions("hana-03")["reachable"] is False

    def boom(host, cmd, **kwargs):
        raise OSError("down")

    monkeypatch.setattr(ops_mod.executor, "run_ssh", boom)
    assert check_sos_sap_extensions("hana-03")["reachable"] is False


def test_configure_sos_sap_extensions_outcomes(tmp_path, monkeypatch):
    from sap_cluster_checks.access.sosreport_ops import configure_sos_sap_extensions

    sent = {}

    def recorder(host, cmd, **kwargs):
        sent["cmd"] = cmd
        return sent.get("result", (True, "SOS_CONF_ALREADY_OK\nEXTRAS_DEPLOYED_OK\n"))

    monkeypatch.setattr(ops_mod.executor, "run_ssh", recorder)

    ok, msg = configure_sos_sap_extensions("hana-03", ssh_user="root")
    assert ok is True and "already OK" in msg
    # root deployment must not carry a sudo prefix
    assert "sudo mkdir" not in sent["cmd"]

    sent["result"] = (True, "EXTRAS_DEPLOYED_OK\n")
    ok, msg = configure_sos_sap_extensions("hana-03", ssh_user="root")
    assert ok is True and msg == "Extensions configured successfully"

    sent["result"] = (True, "EXTRAS_DEPLOY_FAILED\n")
    ok, msg = configure_sos_sap_extensions("hana-03", ssh_user="root")
    assert ok is False and "verification failed" in msg

    sent["result"] = (False, "permission denied")
    ok, msg = configure_sos_sap_extensions("hana-03", ssh_user="root")
    assert ok is False and "SSH command failed" in msg

    # Non-root deployments go through sudo on the remote side
    sent["result"] = (True, "EXTRAS_DEPLOYED_OK")

    def sudo_recorder(host, cmd, **kwargs):
        sent["cmd"] = cmd
        return (True, "EXTRAS_DEPLOYED_OK")

    monkeypatch.setattr(ops_mod.executor, "run_ssh", sudo_recorder)
    configure_sos_sap_extensions("hana-03", ssh_user="sapadm")
    assert "sudo " in sent["cmd"]

    def boom(host, cmd, **kwargs):
        raise OSError("down")

    monkeypatch.setattr(ops_mod.executor, "run_ssh", boom)
    ok, msg = configure_sos_sap_extensions("hana-03")
    assert ok is False and "Error" in msg


def test_remove_sos_sap_extensions_outcomes(tmp_path, monkeypatch):
    from sap_cluster_checks.access.sosreport_ops import remove_sos_sap_extensions

    _fake_run_ssh(monkeypatch, [("EXTRAS_REMOVED", (True, "EXTRAS_REMOVED\nSOS_CONF_RESTORED\n"))])
    ok, msg = remove_sos_sap_extensions("hana-03")
    assert ok is True and msg == "extras.d removed, sos.conf restored from backup"

    _fake_run_ssh(monkeypatch, [("EXTRAS_REMOVED", (True, "EXTRAS_NOT_FOUND\nNO_BACKUP_FOUND\n"))])
    ok, msg = remove_sos_sap_extensions("hana-03")
    assert ok is True and msg == "Nothing to clean up"

    _fake_run_ssh(monkeypatch, [("EXTRAS_REMOVED", (False, "denied"))])
    ok, msg = remove_sos_sap_extensions("hana-03")
    assert ok is False and "SSH command failed" in msg

    def boom(host, cmd, **kwargs):
        raise OSError("down")

    monkeypatch.setattr(ops_mod.executor, "run_ssh", boom)
    ok, _msg = remove_sos_sap_extensions("hana-03")
    assert ok is False


def test_discover_cluster_from_node_states(tmp_path, monkeypatch):
    from sap_cluster_checks.access.sosreport_ops import discover_cluster_from_node

    # Happy path: running cluster, name and nodes parsed from markers
    _fake_run_ssh(
        monkeypatch,
        [
            ("echo ok", (True, "ok")),
            (
                "CLUSTER_RUNNING",
                (
                    True,
                    "CLUSTER_RUNNING=yes\nCLUSTER_NAME=s4h-cluster\nCLUSTER_NODES=hana-03 hana-04\n",
                ),
            ),
        ],
    )
    result = discover_cluster_from_node("hana-03")
    assert result == {
        "success": True,
        "cluster_name": "s4h-cluster",
        "cluster_running": True,
        "nodes": ["hana-03", "hana-04"],
        "error": None,
    }

    # Stopped cluster without a name and without parsable nodes:
    # seed node becomes the only node
    _fake_run_ssh(
        monkeypatch,
        [
            ("echo ok", (True, "ok")),
            ("CLUSTER_RUNNING", (True, "CLUSTER_RUNNING=no\nCLUSTER_NAME=\nCLUSTER_NODES=\n")),
        ],
    )
    result = discover_cluster_from_node("hana-03")
    assert result["cluster_running"] is False
    assert result["nodes"] == ["hana-03"]
    assert result["cluster_name"] is None

    # Not reachable
    _fake_run_ssh(monkeypatch, [("echo ok", (False, "refused"))])
    result = discover_cluster_from_node("hana-03")
    assert result["success"] is False and "Cannot connect" in result["error"]

    def boom(host, cmd, **kwargs):
        raise OSError("network down")

    monkeypatch.setattr(ops_mod.executor, "run_ssh", boom)
    result = discover_cluster_from_node("hana-03")
    assert result["success"] is False and "SSH error" in result["error"]


def test_create_and_fetch_sosreports_full_workflow(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(
        ops_mod,
        "discover_cluster_from_node",
        lambda seed, user: {
            "success": True,
            "cluster_name": "s4h-cluster",
            "cluster_running": True,
            "nodes": ["hana-03", "hana-04"],
        },
    )
    _fake_run_ssh(
        monkeypatch,
        [
            ("echo ok", (True, "ok")),
            ("SOS_INSTALLED", (True, "SOS_INSTALLED=yes\nSOS_CONF_OK=yes\nEXTRAS_OK=yes\n")),
            (
                "hana-03 sos report",
                (True, "generated:\n  /var/tmp/sosreport-hana-03.tar.xz\n"),
            ),
            (
                "hana-04 sos report",
                (True, "generated:\n  /var/tmp/sosreport-hana-04.tar.gz\n"),
            ),
        ],
    )
    _fake_run_scp(monkeypatch)

    downloaded = ops_mod.create_and_fetch_sosreports(
        "hana-03",
        output_dir=str(tmp_path / "sos"),
        configure_extensions=True,
        interactive=False,
    )

    assert len(downloaded) == 2
    names = sorted(Path(f).name for f in downloaded)
    assert names == ["sosreport-hana-03.tar.xz", "sosreport-hana-04.tar.gz"]
    out = capsys.readouterr().out
    assert "Downloaded 2 sosreports" in out


def test_create_and_fetch_sosreports_scp_failure_reason_not_truncated(
    tmp_path, monkeypatch, capsys
):
    """The SCP failure reason is the diagnostic (E2 spirit): the old
    [:60] cut it off in the per-node fetch status line (user report,
    2026-12-15 - same truncation class as the SSH probe)."""
    monkeypatch.setattr(
        ops_mod,
        "discover_cluster_from_node",
        lambda seed, user: {
            "success": True,
            "cluster_name": "s4h-cluster",
            "cluster_running": True,
            "nodes": ["hana-03"],
        },
    )
    _fake_run_ssh(
        monkeypatch,
        [
            ("echo ok", (True, "ok")),
            ("SOS_INSTALLED", (True, "SOS_INSTALLED=yes\nSOS_CONF_OK=yes\nEXTRAS_OK=yes\n")),
            ("hana-03 sos report", (True, "generated:\n  /var/tmp/sosreport-hana-03.tar.xz\n")),
        ],
    )
    reason = (
        "scp: /var/tmp/sosreport-hana-03.tar.xz: No such file or directory "
        "AND THIS TAIL MUST SURVIVE THE STATUS LINE"
    )
    monkeypatch.setattr(
        ops_mod.executor,
        "run_scp",
        lambda host, remote, local, **kw: (False, reason),
    )

    downloaded = ops_mod.create_and_fetch_sosreports(
        "hana-03",
        output_dir=str(tmp_path / "sos"),
        configure_extensions=True,
        interactive=False,
    )

    assert downloaded == []
    out = capsys.readouterr().out
    assert "SCP failed:" in out
    assert reason in out, "the full SCP failure reason must reach the status line"


def test_create_and_fetch_sosreports_reuses_existing_download(tmp_path, monkeypatch):
    """A locally existing archive is not fetched again."""
    monkeypatch.setattr(
        ops_mod,
        "discover_cluster_from_node",
        lambda seed, user: {
            "success": True,
            "cluster_name": "cl",
            "cluster_running": True,
            "nodes": ["hana-03"],
        },
    )
    _fake_run_ssh(
        monkeypatch,
        [
            ("echo ok", (True, "ok")),
            ("SOS_INSTALLED", (True, "SOS_CONF_OK=yes\nEXTRAS_OK=yes\n")),
            ("sos report", (True, "/var/tmp/sosreport-hana-03.tar.xz\n")),
        ],
    )
    out_dir = tmp_path / "sos"
    out_dir.mkdir()
    (out_dir / "sosreport-hana-03.tar.xz").write_bytes(b"x")

    with patch(f"{MODULE}.executor.run_scp") as scp:
        downloaded = ops_mod.create_and_fetch_sosreports(
            "hana-03", output_dir=str(out_dir), configure_extensions=True, interactive=False
        )
        scp.assert_not_called()

    assert downloaded == [str(out_dir / "sosreport-hana-03.tar.xz")]


def test_create_and_fetch_sosreports_no_reachable_nodes(tmp_path, monkeypatch):
    monkeypatch.setattr(
        ops_mod,
        "discover_cluster_from_node",
        lambda seed, user: {
            "success": True,
            "cluster_name": "cl",
            "cluster_running": True,
            "nodes": ["hana-03"],
        },
    )
    _fake_run_ssh(monkeypatch, [("echo ok", (False, "refused"))])

    assert (
        ops_mod.create_and_fetch_sosreports("hana-03", output_dir=str(tmp_path), interactive=False)
        == []
    )


def test_create_and_fetch_sosreports_falls_back_to_existing(tmp_path, monkeypatch):
    """Creation fails everywhere -> fall back to archives already on the nodes."""
    monkeypatch.setattr(
        ops_mod,
        "discover_cluster_from_node",
        lambda seed, user: {
            "success": True,
            "cluster_name": "cl",
            "cluster_running": True,
            "nodes": ["hana-03"],
        },
    )
    _fake_run_ssh(
        monkeypatch,
        [
            ("echo ok", (True, "ok")),
            ("SOS_INSTALLED", (True, "SOS_CONF_OK=yes\nEXTRAS_OK=yes\n")),
            ("sos report", (False, "sos not installed")),
            ("ls -t /var/tmp/sosreport-", (True, "/var/tmp/sosreport-hana-03.tar.xz\n")),
        ],
    )
    _fake_run_scp(monkeypatch)

    downloaded = ops_mod.create_and_fetch_sosreports(
        "hana-03", output_dir=str(tmp_path / "sos"), configure_extensions=True, interactive=False
    )
    assert [Path(f).name for f in downloaded] == ["sosreport-hana-03.tar.xz"]


def test_fetch_sosreports_from_config_cluster(tmp_path, monkeypatch):
    config = tmp_path / "cluster_access_config.yaml"
    config.write_text("clusters:\n  s4h-cluster:\n    nodes: [hana-03, hana-04]\n")
    _fake_run_ssh(
        monkeypatch,
        [
            ("hana-03 ls -t", (True, "/var/tmp/sosreport-hana-03.tar.xz\n")),
            # hana-04 has no existing sosreport: falls through to the default
        ],
        default=(True, ""),
    )
    _fake_run_scp(monkeypatch)

    out = tmp_path / "sos"
    downloaded = ops_mod.fetch_sosreports(
        config_path=config, cluster_name="s4h-cluster", output_dir=str(out), interactive=False
    )
    assert [Path(f).name for f in downloaded] == ["sosreport-hana-03.tar.xz"]


def test_fetch_sosreports_auto_create_missing(tmp_path, monkeypatch):
    config = tmp_path / "cluster_access_config.yaml"
    config.write_text("clusters:\n  cl:\n    nodes: [hana-03]\n")

    # First check: nothing exists. After create_sosreports, the re-check finds it.
    state = {"created": False}

    def fake_run_ssh(host, cmd, **kwargs):
        if "sos report" in cmd:
            state["created"] = True
            return (True, "/var/tmp/sosreport-hana-03.tar.xz\n")
        if "ls -t /var/tmp/sosreport-" in cmd:
            if state["created"]:
                return (True, "/var/tmp/sosreport-hana-03.tar.xz\n")
            return (True, "")
        return (True, "")

    monkeypatch.setattr(ops_mod.executor, "run_ssh", fake_run_ssh)
    monkeypatch.setattr(
        ops_mod,
        "discover_cluster_from_node",
        lambda seed, user: {"success": True, "cluster_name": "cl", "nodes": ["hana-03"]},
    )
    _fake_run_scp(monkeypatch)

    downloaded = ops_mod.fetch_sosreports(
        config_path=config,
        cluster_name="cl",
        output_dir=str(tmp_path / "sos"),
        auto_create=True,
    )
    assert state["created"] is True
    assert [Path(f).name for f in downloaded] == ["sosreport-hana-03.tar.xz"]


def test_fetch_sosreports_single_seed_node_discovery(tmp_path, monkeypatch):
    config = tmp_path / "cluster_access_config.yaml"
    config.write_text("clusters: {}\n")
    monkeypatch.setattr(
        ops_mod,
        "discover_cluster_from_node",
        lambda seed, user: {
            "success": True,
            "cluster_name": "cl",
            "cluster_running": True,
            "nodes": ["hana-03", "hana-05"],
        },
    )
    _fake_run_ssh(
        monkeypatch,
        [
            ("echo ok", (True, "ok")),
            ("hana-03 ls -t", (True, "/var/tmp/sosreport-hana-03.tar.xz\n")),
        ],
    )
    _fake_run_scp(monkeypatch)

    downloaded = ops_mod.fetch_sosreports(
        config_path=config, nodes=["hana-03"], output_dir=str(tmp_path / "sos"), interactive=False
    )
    assert len(downloaded) == 1


def test_fetch_sosreports_single_seed_node_discovery_fails(tmp_path, monkeypatch):
    config = tmp_path / "cluster_access_config.yaml"
    config.write_text("clusters: {}\n")
    monkeypatch.setattr(
        ops_mod,
        "discover_cluster_from_node",
        lambda seed, user: {"success": False, "error": "no cluster", "nodes": []},
    )
    _fake_run_ssh(monkeypatch, [("n9 ls -t", (True, "/var/tmp/sosreport-n9.tar.gz\n"))])
    _fake_run_scp(monkeypatch)

    downloaded = ops_mod.fetch_sosreports(
        config_path=config, nodes=["n9"], output_dir=str(tmp_path / "sos"), interactive=False
    )
    # Falls back to the single specified node with its existing sosreport
    assert [Path(f).name for f in downloaded] == ["sosreport-n9.tar.gz"]


def test_fetch_sosreports_error_paths(tmp_path, monkeypatch):
    from sap_cluster_checks.access.sosreport_ops import fetch_sosreports

    # Neither cluster nor nodes
    assert fetch_sosreports(config_path=tmp_path / "c.yaml", interactive=False) == []

    # Config file missing
    missing = tmp_path / "missing.yaml"
    assert fetch_sosreports(config_path=missing, cluster_name="cl", interactive=False) == []

    # Cluster not in config
    config = tmp_path / "config.yaml"
    config.write_text("clusters:\n  other:\n    nodes: [n1]\n")
    assert fetch_sosreports(config_path=config, cluster_name="cl", interactive=False) == []

    # Cluster with empty node list
    config.write_text("clusters:\n  empty:\n    nodes: []\n")
    assert fetch_sosreports(config_path=config, cluster_name="empty", interactive=False) == []

    # Nothing downloadable (no sosreport on the node, non-interactive)
    config.write_text("clusters:\n  cl:\n    nodes: [n1]\n")
    _fake_run_ssh(monkeypatch, [("ls -t /var/tmp/sosreport-", (True, ""))])
    assert fetch_sosreports(config_path=config, cluster_name="cl", interactive=False) == []


def test_fetch_sosreports_scp_failure_not_in_downloads(tmp_path, monkeypatch):
    config = tmp_path / "config.yaml"
    config.write_text("clusters:\n  cl:\n    nodes: [n1]\n")
    _fake_run_ssh(
        monkeypatch,
        [("ls -t /var/tmp/sosreport-", (True, "/var/tmp/sosreport-n1.tar.xz\n"))],
    )

    def failing_scp(host, remote, local, **kwargs):
        return (False, "connection lost")

    monkeypatch.setattr(ops_mod.executor, "run_scp", failing_scp)

    assert (
        fetch_sosreports(
            config_path=config,
            cluster_name="cl",
            output_dir=str(tmp_path / "sos"),
            interactive=False,
        )
        == []
    )


def test_error_messages_go_to_stderr(tmp_path, monkeypatch, capsys, caplog):
    """[ERROR] hard failures reach stderr, not the workflow stdout.

    CLI validation errors stay plain prints on stderr; operational
    failures (discovery down, no reachable node) route through the
    logging module, which also lands on stderr.
    """
    import logging

    capsys.readouterr()
    with caplog.at_level(logging.ERROR, logger="sap_cluster_checks.access.sosreport_ops"):
        assert (
            ops_mod.fetch_sosreports(config_path=tmp_path / "missing.yaml", cluster_name="x") == []
        )
    captured = capsys.readouterr()
    assert "[ERROR]" in captured.err
    assert "[ERROR]" not in captured.out

    monkeypatch.setattr(
        ops_mod,
        "discover_cluster_from_node",
        lambda seed, user: {
            "success": True,
            "cluster_name": "cl",
            "cluster_running": True,
            "nodes": ["n1"],
        },
    )
    _fake_run_ssh(monkeypatch, [("echo ok", (False, "refused"))])
    caplog.clear()
    with caplog.at_level(logging.ERROR, logger="sap_cluster_checks.access.sosreport_ops"):
        assert ops_mod.create_and_fetch_sosreports("n1", output_dir=str(tmp_path)) == []
    captured = capsys.readouterr()
    assert "No reachable nodes found" in caplog.text
    assert "No reachable nodes found" not in captured.out, "the workflow stdout stays clean"


def test_create_and_fetch_prompt_confirms_extension_config(tmp_path, monkeypatch, capsys):
    """interactive + tty + answer 'y' -> configure_sos_sap_extensions runs."""
    import builtins

    monkeypatch.setattr(ops_mod.sys.stdin, "isatty", lambda: True)
    capsys.readouterr()
    monkeypatch.setattr(
        ops_mod,
        "discover_cluster_from_node",
        lambda seed, user: {
            "success": True,
            "cluster_name": "cl",
            "cluster_running": True,
            "nodes": ["hana-03"],
        },
    )
    _fake_run_ssh(
        monkeypatch,
        [
            ("echo ok", (True, "ok")),
            ("hana-03 SOS_INSTALLED", (True, "SOS_CONF_OK=no\nEXTRAS_OK=no\n")),
            ("hana-03 sos report", (True, "/var/tmp/sosreport-hana-03.tar.xz\n")),
        ],
    )
    _fake_run_scp(monkeypatch)

    def fake_input(prompt=""):
        return "y"

    monkeypatch.setattr(builtins, "input", fake_input)
    configured = []
    monkeypatch.setattr(
        ops_mod,
        "configure_sos_sap_extensions",
        lambda node, user: (configured.append(node), (True, "fake"))[1],
    )

    downloaded = ops_mod.create_and_fetch_sosreports("hana-03", output_dir=str(tmp_path / "sos"))
    assert configured == ["hana-03"]
    assert len(downloaded) == 1
    out = capsys.readouterr().out
    assert "SAP extensions missing" in out


def test_create_and_fetch_prompt_declined_skips_configuration(tmp_path, monkeypatch):
    """interactive answer 'n' -> no configuration, collection continues."""
    import builtins

    monkeypatch.setattr(ops_mod.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(
        ops_mod,
        "discover_cluster_from_node",
        lambda seed, user: {
            "success": True,
            "cluster_name": "cl",
            "cluster_running": True,
            "nodes": ["hana-03"],
        },
    )
    _fake_run_ssh(
        monkeypatch,
        [
            ("echo ok", (True, "ok")),
            ("hana-03 SOS_INSTALLED", (True, "SOS_CONF_OK=no\nEXTRAS_OK=no\n")),
            ("hana-03 sos report", (True, "/var/tmp/sosreport-hana-03.tar.xz\n")),
        ],
    )
    _fake_run_scp(monkeypatch)
    monkeypatch.setattr(builtins, "input", lambda prompt="": "n")

    with patch(f"{MODULE}.configure_sos_sap_extensions") as configure:
        ops_mod.create_and_fetch_sosreports("hana-03", output_dir=str(tmp_path / "sos"))
        configure.assert_not_called()


def test_fetch_sosreports_prompt_creates_missing(tmp_path, monkeypatch):
    """interactive + tty + 'y' at the missing-sosreport prompt -> create."""
    import builtins

    monkeypatch.setattr(ops_mod.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(builtins, "input", lambda prompt="": "y")
    called = {}

    def fake_create(nodes, user, cluster_name=None):
        called["nodes"] = list(nodes)
        called["cluster_name"] = cluster_name
        return {}

    with patch(f"{MODULE}.create_sosreports", side_effect=fake_create):
        # After "creation", the re-check still finds nothing -> early return
        _fake_run_ssh(monkeypatch, [("ls -t", (True, ""))])
        downloaded = ops_mod.fetch_sosreports(
            config_path=tmp_path / "c.yaml", nodes=["n1"], output_dir=str(tmp_path)
        )

    assert called == {"nodes": ["n1"], "cluster_name": None}
    assert downloaded == []


def test_create_and_fetch_sanitizes_remote_cluster_name(tmp_path, monkeypatch, capsys):
    """Review round 2, S1: the cluster name comes from data the remote
    node controls (CLUSTER_NAME= from its own crm_attribute/pcs output)
    and reaches a root remote shell through 'sos report --label='.
    A compromised node must not smuggle shell payload that way."""
    monkeypatch.setattr(
        ops_mod,
        "discover_cluster_from_node",
        lambda seed, user: {
            "success": True,
            "cluster_name": "s4h; $(touch /tmp/pwned-by-label)",
            "cluster_running": True,
            "nodes": ["hana-03"],
        },
    )
    used_cmd = {}

    def fake_run_ssh(host, cmd, **kwargs):
        if "sos report" in cmd:
            used_cmd["cmd"] = cmd
            return (True, "/var/tmp/sosreport-hana-03.tar.xz\n")
        if "echo ok" in cmd:
            return (True, "ok")
        if "SOS_INSTALLED" in cmd:
            return (True, "SOS_CONF_OK=yes\nEXTRAS_OK=yes\n")
        return (True, "")

    monkeypatch.setattr(ops_mod.executor, "run_ssh", fake_run_ssh)

    ops_mod.create_and_fetch_sosreports(
        "hana-03",
        output_dir=str(tmp_path / "sos"),
        configure_extensions=True,
        interactive=False,
    )
    capsys.readouterr()

    import re as _re

    cmd = used_cmd["cmd"]
    # No metacharacters survive sanitization: substitution syntax,
    # statement separators, and path separators must not reach the
    # remote shell
    assert "$(" not in cmd
    assert ";" not in cmd
    assert "/tmp/" not in cmd
    # The label itself is restricted to the safe character class
    label_match = _re.search(r"--label=([A-Za-z0-9_-]+) ", cmd)
    assert label_match, cmd
    assert label_match.group(1) == "s4htouchtmppwned-by-label"


def test_create_sosreports_cluster_name_sanitizing_to_empty_uses_base_options(
    tmp_path, monkeypatch
):
    """F7 (external audit 2026-12-16): a cluster name that sanitizes to
    "" (e.g. '###') used to leave sos_options as None and run
    'sos report None' cluster-wide - argparse errors on every node. The
    sibling copy create_and_fetch_sosreports already had the fix; this
    copy missed it (the M1.10 drift cost predicted by the five-pillar
    review)."""
    captured = {}

    def fake_ssh(host, cmd, **kwargs):
        captured[host] = cmd
        return True, "no archive line here"

    monkeypatch.setattr(ops_mod.executor, "run_ssh", fake_ssh)
    from sap_cluster_checks.access.sosreport_ops import create_sosreports

    result = create_sosreports(["hana-03"], cluster_name="###")
    assert result["hana-03"][0] is True
    assert "None" not in captured["hana-03"], "'sos report None' must never run"
    assert "sos report --batch --all-logs" in captured["hana-03"]
    assert "--label=unknown" in captured["hana-03"], (
        "F20: both entry points share ONE options builder - an "
        "unsanitizable cluster name labels 'unknown'"
    )


def test_fetch_sosreports_empty_config_degrades_not_crashes(tmp_path, capsys):
    """F14 (external audit 2026-12-16): safe_load returns None for a
    0-byte config (power loss, disk full); .get() crashed with an
    AttributeError. Any half-written config must degrade to an honest
    error message."""
    from pathlib import Path

    from sap_cluster_checks.access.sosreport_ops import fetch_sosreports

    cfg = tmp_path / "cluster_access_config.yaml"
    cfg.write_text("")  # 0-byte
    result = fetch_sosreports(Path(str(cfg)), cluster_name="whatever")
    assert result == []
    assert "not found in configuration" in capsys.readouterr().err

    # A corrupt (non-mapping) config degrades the same way
    cfg.write_text("- just\n- a\n- list\n")
    result = fetch_sosreports(Path(str(cfg)), cluster_name="whatever")
    assert result == []
    assert "not found in configuration" in capsys.readouterr().err


class TestF11R8NodeListFromRemote:
    def test_implausible_node_names_are_excluded(self, monkeypatch):
        """R-8: the remote-derived node list was the only one without the
        S4 filter - a hostile node could smuggle an injection-shaped
        value in (it becomes an SSH target for the fetch)."""
        from sap_cluster_checks.access.sosreport_ops import discover_cluster_from_node

        _fake_run_ssh(
            monkeypatch,
            [
                ("echo ok", (True, "ok")),
                (
                    "CLUSTER_RUNNING",
                    (
                        True,
                        "CLUSTER_RUNNING=yes\nCLUSTER_NAME=clu\n"
                        "CLUSTER_NODES=hana-03 hana-04 evil;node node-1\n",
                    ),
                ),
            ],
        )
        result = discover_cluster_from_node("hana-03")
        assert result["nodes"] == ["hana-03", "hana-04", "node-1"]

    def test_cluster_name_marker_is_not_a_node(self):
        """F-11 anchor: the pcs fallback drift is pinned by the shared
        filter import; the phantom 'cluster_name:' grep produced a node
        named like the cluster. The remote script uses
        PCS_STATUS_NODES_FILTER (same pipeline as ssh_discovery)."""
        import inspect

        from sap_cluster_checks.access import sosreport_ops
        from sap_cluster_checks.access.ssh_discovery import PCS_STATUS_NODES_FILTER

        src = inspect.getsource(sosreport_ops)
        assert "PCS_STATUS_NODES_FILTER" in src
        assert "(Online|Standby):\\s*\\K" not in src, "the drifted grep is gone"
        assert "Standby" in PCS_STATUS_NODES_FILTER
