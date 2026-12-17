"""cli.py coverage round 3 (improvements plan rev 4, P2, last coverage module).

Driven through cli.main() and direct method calls with stubbed steps
where the flow would otherwise run a real check:

- quick-exit actions of main() (--report, --suggest with saved config,
  --list-steps, --export-ansible, the -u action dispatch)
- the pure majority-maker gate, the debug banner
- _detect_sbd_fencing_in_use branches (sosreport + engine failure)
- the -u result dispatch (hosts, hosts_file, sosreport, continue,
  fetch_sosreports, None)
- --guide, --install (static/dynamic/corrupt-config fallback)
- --suggest auto (no status, corrupt status, packages missing, skip
  filter, nothing failed, multiple failed)
- --fetch-sosreports / --collect-sosreports dispatch
- interactive startup dispatch (quit, local, host list)
- --show-config / --delete-reports / --list-rules dispatch
- the run flow (PDF-missing info, --reuse-config env var,
  --access-only, healthy exit with PDF open, KeyboardInterrupt exits,
  the menu loop and its _new_check factory)
- _build_cluster_report_data branches (cluster-name fallback,
  clone-max fallbacks, majority-maker merge, install-status probe
  failure, cluster-running detection)
- _rhel_major_from_config and _open_pdf_if_possible
"""

import os
import sys
from types import SimpleNamespace

import pytest
import yaml

from sap_cluster_checks.cli import ClusterHealthCheck


def _write_config(tmp_path, clusters=None, nodes=None):
    config = {}
    if clusters:
        config["clusters"] = clusters
    if nodes:
        config["nodes"] = nodes
    p = tmp_path / "cluster_access_config.yaml"
    p.write_text(yaml.dump(config))
    return tmp_path


class TestMajorityMakerGate:
    def test_pure_helper_scales_and_filters(self, tmp_path):
        fn = ClusterHealthCheck._majority_makers_from_resource_config
        rc = {"majority_makers": ["mm1", "mm2"], "majority_maker": "mm0"}
        assert fn(rc, "Scale-Out", ["mm0", "mm1", "mm2"]) == ["mm0", "mm1", "mm2"]
        assert fn(rc, "Scale-Out", ["mm1", "mm2"]) == ["mm1", "mm2"], (
            "the legacy singular majority_maker is merged but filtered by membership"
        )
        assert fn(rc, "Scale-Up", ["mm1"]) == [], "Scale-Up excluded nodes are app servers"
        assert fn(rc, "Scale-Out", []) == ["mm0", "mm1", "mm2"], "empty node list keeps the plural"

    def test_production_shape(self, tmp_path):
        fn = ClusterHealthCheck._majority_makers_from_resource_config
        # ndc restructure: stale avoid for removed ndc2hana03
        rc = {"majority_makers": ["ndc1hana03", "ndc2hana03"]}
        members = ["ndc1hana01", "ndc1hana02", "ndc1hana03", "ndc2hana01", "ndc2hana02"]
        assert fn(rc, "Scale-Out", members) == ["ndc1hana03"], (
            "stale avoids for removed nodes are filtered by membership"
        )

    def test_no_majority_data_yields_empty(self, tmp_path):
        fn = ClusterHealthCheck._majority_makers_from_resource_config
        assert fn({"available": False}, "Scale-Out", []) == []


class TestDebugBanner:
    def test_debug_banner_prints_config_overview(self, tmp_path, capsys):
        check = ClusterHealthCheck(config_dir=str(tmp_path), verbosity=3)
        check.print_banner()
        out = capsys.readouterr().out
        assert "DEBUG MODE ENABLED" in out
        assert "Config directory:" in out
        assert str(tmp_path) in out


class TestQuickExitActions:
    def test_report_action_renders_and_exits_zero(self, tmp_path, monkeypatch):
        from sap_cluster_checks import cli

        report = tmp_path / "20261214_101500_clu1.yaml"
        report.write_text(
            yaml.dump(
                {
                    "version": "1.0.0",
                    "cluster_name": "clu1",
                    "nodes": ["n1"],
                    "results": [],
                    "summary": {},
                }
            )
        )
        monkeypatch.setattr(sys, "argv", ["p", "--report", str(report)])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0

    def test_report_action_missing_file_exits_one(self, tmp_path, monkeypatch):
        from sap_cluster_checks import cli

        monkeypatch.setattr(sys, "argv", ["p", "--report", str(tmp_path / "nope.yaml")])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 1

    def test_list_steps_exits_zero(self, tmp_path, monkeypatch, capsys):
        from sap_cluster_checks import cli

        monkeypatch.setattr(sys, "argv", ["p", "--list-steps", "--config-dir", str(tmp_path)])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        assert "Health Check - Steps" in capsys.readouterr().out

    def test_suggest_with_saved_config_exits_zero(self, tmp_path, monkeypatch, capsys):
        from sap_cluster_checks import cli
        from sap_cluster_checks.lib.install_checks import make_status_dict

        _write_config(tmp_path, nodes={"n1": {"preferred_method": "ssh"}})
        # Stub the probe chain: the live SSH probe against the fictional
        # node would hang for the full connect timeout. The canned status
        # exercises the dynamic-guide happy path (status summary + phases).
        canned = make_status_dict("n1", "ssh")
        canned.update(
            {
                "subscription_registered": True,
                "repos_enabled": True,
                "packages_installed": True,
                "hacluster_password": True,
                "pcsd_running": True,
                "pcsd_enabled": True,
                "nodes_authenticated": True,
                "corosync_conf_exists": True,
                "cib_exists": True,
                "cluster_configured": True,
                "corosync_running": True,
                "pacemaker_running": True,
                "cluster_enabled": True,
                "cluster_online": True,
                "stonith_enabled": True,
                "stonith_configured": True,
                "hana_installed": True,
                "hana_resources": True,
                "cluster_name": "clu1",
                "cluster_nodes": ["n1"],
                "rhel_version": "9.4",
            }
        )
        monkeypatch.setattr(
            cli.ClusterHealthCheck,
            "check_install_status",
            lambda self, node=None, method="ssh", user=None: canned,
        )
        monkeypatch.setattr(
            sys, "argv", ["p", "--suggest", "install", "--config-dir", str(tmp_path)]
        )
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0, "the guide prints for a saved config and exits 0"
        out = capsys.readouterr().out
        assert "Current Installation Status" in out, "the dynamic guide status summary prints"
        assert "pacemaker" in out.lower()

    def test_export_ansible_with_saved_config(self, tmp_path, monkeypatch, capsys):
        from sap_cluster_checks import cli

        _write_config(tmp_path, clusters={"clu1": {"sid": "S4D", "nodes": ["n1", "n2"]}})
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "p",
                "--export-ansible",
                "clu1",
                str(tmp_path / "vars.yml"),
                "--config-dir",
                str(tmp_path),
            ],
        )
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        content = (tmp_path / "vars.yml").read_text()
        assert "sap_hana_ha_pacemaker_hana_sid" in content

    def test_usage_scan_local_action_sets_local_mode(self, tmp_path, monkeypatch):
        from sap_cluster_checks import cli

        seen = {}

        def fake_scan(base_dir=None, seed_hosts=None):
            return {"action": "local"}

        monkeypatch.setattr(cli, "run_usage_scan", fake_scan)

        def fake_run(self, force_rediscover=False, skip_steps=None):
            seen["local_mode"] = self.local_mode
            return 0

        monkeypatch.setattr(cli.ClusterHealthCheck, "run_all_checks", fake_run)
        monkeypatch.setattr(
            sys,
            "argv",
            ["p", "-u", "--config-dir", str(tmp_path), "--no-pdf", "--no-update-check"],
        )
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        assert seen["local_mode"] is True, "-u local dispatch must set local mode"


class TestSbdFenceDetectionBranches:
    def test_sosreport_sbd_config_detects(self, tmp_path):
        check = ClusterHealthCheck(config_dir=str(tmp_path))
        # the sosreport branch reads the node's sosreport_path
        sos_dir = tmp_path / "sosreport-n1-12345678-x"
        (sos_dir / "etc").mkdir(parents=True)
        check.access_config = type("C", (), {"nodes": {"n1": {"sosreport_path": str(sos_dir)}}})()

        # place an sbd config in the sosreport
        sbd_path = sos_dir / "etc" / "sysconfig" / "sbd"
        sbd_path.parent.mkdir(parents=True)
        sbd_path.write_text("SBD_DEVICE=/dev/sda\n")
        assert check._detect_sbd_fencing_in_use() is True


class TestSbdGateEngineFailure:
    def test_engine_probe_failure_falls_through_to_sosreport(self, tmp_path):
        check = ClusterHealthCheck(config_dir=str(tmp_path))

        class _BrokenEngine:
            def get_cluster_resources_config(self):
                raise RuntimeError("cib unreadable")

        check.rules_engine = _BrokenEngine()
        sos_dir = tmp_path / "sosreport-n1-12345678-x"
        (sos_dir / "etc" / "sysconfig").mkdir(parents=True)
        (sos_dir / "etc" / "sysconfig" / "sbd").write_text("SBD_DEVICE=/dev/sda\n")
        check.access_config = SimpleNamespace(nodes={"n1": {"sosreport_path": str(sos_dir)}})
        assert check._detect_sbd_fencing_in_use() is True, (
            "the engine probe failing must not break SBD detection"
        )


class TestInitDispatchManifestFailure:
    def test_missing_dispatch_manifest_exits_one(self, tmp_path, monkeypatch, capsys):
        from sap_cluster_checks import cli

        class _BrokenDispatch:
            def __init__(self, manifest_path=None):
                pass

            def load(self):
                return False

        monkeypatch.setattr(cli, "CheckDispatch", _BrokenDispatch)
        with pytest.raises(SystemExit) as exc:
            cli.ClusterHealthCheck(config_dir=str(tmp_path))
        assert exc.value.code == 1
        out = capsys.readouterr().out
        assert "rules/check_dispatch.yaml: not found or invalid" in out
        assert "Re-clone" in out


class TestReportDataBranches:
    """_build_cluster_report_data: auto-detection and fallback branches."""

    def _check(self, tmp_path):
        check = ClusterHealthCheck(config_dir=str(tmp_path))
        check.access_config = SimpleNamespace(clusters={}, nodes={"n1": {}})
        return check

    def test_cluster_name_falls_back_to_latest_discovered(self, tmp_path):
        check = self._check(tmp_path)
        check.access_config = SimpleNamespace(
            clusters={
                "cA": {"nodes": ["nx"], "discovered_at": "2026-01-01"},
                "cB": {"nodes": ["ny"], "discovered_at": "2026-12-01"},
            },
            nodes={"n1": {}},
        )
        data = check._build_cluster_report_data()
        assert data.cluster_name == "cB", "no node match must pick the latest discovery"

    def test_clone_max_garbage_defaults_to_scale_up(self, tmp_path, monkeypatch):
        check = self._check(tmp_path)
        check.access_config = SimpleNamespace(
            clusters={"c1": {"nodes": ["n1"], "clone_max": "abc"}},
            nodes={"n1": {}},
        )
        monkeypatch.setattr(check, "_extract_cluster_config", lambda name=None: {})
        data = check._build_cluster_report_data()
        assert data.cluster_type == "Scale-Up", "unparseable clone_max must default, not crash"

    def test_clone_max_over_two_is_scale_out_and_merges_majority_makers(
        self, tmp_path, monkeypatch
    ):
        check = self._check(tmp_path)
        check.access_config = SimpleNamespace(
            clusters={"c1": {"nodes": ["n1", "mm0", "mm1"], "clone_max": 4}},
            nodes={"n1": {}, "mm0": {}, "mm1": {}},
        )
        check.majority_makers = ["existing_mm"]
        monkeypatch.setattr(check, "_extract_cluster_config", lambda name=None: {})

        class _Engine:
            def get_data_source_info(self):
                return {}

            def get_cluster_resources_config(self):
                return {
                    "available": True,
                    "majority_makers": ["mm1"],
                    "majority_maker": "mm0",
                }

        check.rules_engine = _Engine()
        data = check._build_cluster_report_data()
        assert data.cluster_type == "Scale-Out"
        assert data.majority_makers == ["existing_mm", "mm0", "mm1"], (
            "resource-config majority makers merge into the reported list"
        )

    def test_install_status_probe_failure_is_swallowed(self, tmp_path, monkeypatch):
        check = self._check(tmp_path)

        def boom():
            raise RuntimeError("probe down")

        monkeypatch.setattr(check, "check_install_status", boom)
        monkeypatch.setattr(check, "_extract_cluster_config", lambda name=None: {})
        data = check._build_cluster_report_data()
        assert data.install_status == {}, "a failing probe must yield empty status, not a crash"

    def test_cluster_configured_but_stopped_reports_not_running(self, tmp_path, monkeypatch):
        check = self._check(tmp_path)
        canned = {"corosync_conf_exists": True, "cib_exists": True, "pacemaker_running": False}
        monkeypatch.setattr(check, "check_install_status", lambda: canned)
        monkeypatch.setattr(check, "_extract_cluster_config", lambda name=None: {})
        data = check._build_cluster_report_data()
        assert data.cluster_running is False, (
            "cluster config present but pacemaker down must report not running"
        )


class TestRhelMajorFromConfig:
    def test_extracts_major_from_saved_config(self, tmp_path):
        from sap_cluster_checks.cli import _rhel_major_from_config

        _write_config(
            tmp_path, clusters={"c1": {"rhel_version": "9.4"}, "c2": {"rhel_version": "unknown"}}
        )
        assert _rhel_major_from_config(tmp_path) == 9

    def test_missing_config_defaults_to_nine(self, tmp_path):
        from sap_cluster_checks.cli import _rhel_major_from_config

        assert _rhel_major_from_config(tmp_path) == 9

    def test_corrupt_config_is_swallowed_and_defaults(self, tmp_path):
        from sap_cluster_checks.cli import _rhel_major_from_config

        (tmp_path / "cluster_access_config.yaml").write_text("a: [1,")
        assert _rhel_major_from_config(tmp_path) == 9


class TestOpenPdfIfPossible:
    def test_linux_opens_with_xdg_open(self, tmp_path, monkeypatch, capsys):
        from sap_cluster_checks.cli import _open_pdf_if_possible

        calls = []
        monkeypatch.setattr(
            "subprocess.Popen",
            lambda *a, **kw: calls.append((a, kw)) or SimpleNamespace(),
        )
        monkeypatch.setattr("platform.system", lambda: "Linux")
        pdf = tmp_path / "out.pdf"
        _open_pdf_if_possible(pdf)
        assert calls[0][0][0] == ["xdg-open", str(pdf)]
        assert "Opening PDF..." in capsys.readouterr().out

    def test_macos_opens_with_open(self, tmp_path, monkeypatch, capsys):
        from sap_cluster_checks.cli import _open_pdf_if_possible

        calls = []
        monkeypatch.setattr(
            "subprocess.Popen",
            lambda *a, **kw: calls.append((a, kw)) or SimpleNamespace(),
        )
        monkeypatch.setattr("platform.system", lambda: "Darwin")
        _open_pdf_if_possible(tmp_path / "out.pdf")
        assert calls[0][0][0] == ["open", str(tmp_path / "out.pdf")]

    def test_windows_uses_startfile(self, tmp_path, monkeypatch):
        from sap_cluster_checks import cli

        calls = []
        monkeypatch.setattr("platform.system", lambda: "Windows")
        monkeypatch.setattr(cli.os, "startfile", lambda p: calls.append(p), raising=False)
        cli._open_pdf_if_possible(tmp_path / "out.pdf")
        assert calls == [str(tmp_path / "out.pdf")]

    def test_viewer_failure_never_raises(self, tmp_path, monkeypatch):
        from sap_cluster_checks.cli import _open_pdf_if_possible

        def boom(*a, **kw):
            raise OSError("no viewer")

        monkeypatch.setattr("subprocess.Popen", boom)
        monkeypatch.setattr("platform.system", lambda: "Linux")
        _open_pdf_if_possible(tmp_path / "out.pdf")  # must not raise


class TestUsageScanDispatch:
    """The -u result dispatch in main(): every action maps args and continues."""

    def _patch_run(self, monkeypatch, cli, ret=0):
        seen = {}

        def fake_run(self, force_rediscover=False, skip_steps=None):
            seen["instance"] = self
            return ret

        monkeypatch.setattr(cli.ClusterHealthCheck, "run_all_checks", fake_run)
        return seen

    def test_scan_returning_none_exits_zero(self, tmp_path, monkeypatch):
        from sap_cluster_checks import cli

        monkeypatch.setattr(cli, "run_usage_scan", lambda base_dir=None, seed_hosts=None: None)
        monkeypatch.setattr(
            sys, "argv", ["p", "-u", "--config-dir", str(tmp_path), "--no-update-check"]
        )
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0

    def test_hosts_action_writes_temp_hosts_file(self, tmp_path, monkeypatch):
        from sap_cluster_checks import cli

        monkeypatch.setattr(
            cli,
            "run_usage_scan",
            lambda base_dir=None, seed_hosts=None: {"action": "hosts", "hosts": ["h1", "h2"]},
        )
        monkeypatch.setattr(
            "sap_cluster_checks.lib.utils.write_temp_hosts_file",
            lambda hosts: "/tmp/fake_hosts.txt",
        )
        seen = self._patch_run(monkeypatch, cli)
        monkeypatch.setattr(
            sys, "argv", ["p", "-u", "--config-dir", str(tmp_path), "--no-pdf", "--no-update-check"]
        )
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        assert seen["instance"].hosts_file == "/tmp/fake_hosts.txt"

    def test_hosts_file_action_uses_returned_path(self, tmp_path, monkeypatch):
        from sap_cluster_checks import cli

        monkeypatch.setattr(
            cli,
            "run_usage_scan",
            lambda base_dir=None, seed_hosts=None: {
                "action": "hosts_file",
                "hosts_file": "/tmp/hf.txt",
            },
        )
        seen = self._patch_run(monkeypatch, cli)
        monkeypatch.setattr(
            sys, "argv", ["p", "-u", "--config-dir", str(tmp_path), "--no-pdf", "--no-update-check"]
        )
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        assert seen["instance"].hosts_file == "/tmp/hf.txt"

    def test_sosreport_action_sets_sosreport_dir(self, tmp_path, monkeypatch):
        from sap_cluster_checks import cli

        sos_dir = tmp_path / "sos"
        monkeypatch.setattr(
            cli,
            "run_usage_scan",
            lambda base_dir=None, seed_hosts=None: {
                "action": "sosreport",
                "sosreport_dir": str(sos_dir),
            },
        )
        seen = self._patch_run(monkeypatch, cli)
        monkeypatch.setattr(
            sys, "argv", ["p", "-u", "--config-dir", str(tmp_path), "--no-pdf", "--no-update-check"]
        )
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        assert seen["instance"].sosreport_dir == str(sos_dir)

    def test_continue_action_overrides_config_dir(self, tmp_path, monkeypatch):
        from sap_cluster_checks import cli

        other = tmp_path / "saved"
        monkeypatch.setattr(
            cli,
            "run_usage_scan",
            lambda base_dir=None, seed_hosts=None: {"action": "continue", "config_dir": str(other)},
        )
        monkeypatch.setattr(cli, "interactive_startup", lambda config_path: (["local"], True))
        seen = self._patch_run(monkeypatch, cli)
        monkeypatch.setattr(
            sys, "argv", ["p", "-u", "--config-dir", str(tmp_path), "--no-pdf", "--no-update-check"]
        )
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        assert str(seen["instance"].config_dir) == str(other)

    def test_fetch_sosreports_action_downloads_then_continues(self, tmp_path, monkeypatch):
        from sap_cluster_checks import cli

        out_dir = tmp_path / "fetched"
        monkeypatch.setattr(
            cli,
            "run_usage_scan",
            lambda base_dir=None, seed_hosts=None: {
                "action": "fetch_sosreports",
                "seed_node": "n1",
                "output_dir": str(out_dir),
            },
        )
        calls = {}
        monkeypatch.setattr(
            cli,
            "create_and_fetch_sosreports",
            lambda **kw: calls.update(kw) or 3,
        )
        seen = self._patch_run(monkeypatch, cli)
        monkeypatch.setattr(
            sys, "argv", ["p", "-u", "--config-dir", str(tmp_path), "--no-pdf", "--no-update-check"]
        )
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        assert calls["seed_node"] == "n1"
        assert seen["instance"].sosreport_dir == str(out_dir)

    def test_fetch_sosreports_action_empty_download_exits_one(self, tmp_path, monkeypatch, capsys):
        from sap_cluster_checks import cli

        monkeypatch.setattr(
            cli,
            "run_usage_scan",
            lambda base_dir=None, seed_hosts=None: {
                "action": "fetch_sosreports",
                "seed_node": "n1",
                "output_dir": str(tmp_path),
            },
        )
        monkeypatch.setattr(cli, "create_and_fetch_sosreports", lambda **kw: 0)
        monkeypatch.setattr(
            sys, "argv", ["p", "-u", "--config-dir", str(tmp_path), "--no-pdf", "--no-update-check"]
        )
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 1
        assert "No SOSreports were collected" in capsys.readouterr().out


class TestGuideAndInstallActions:
    def test_guide_action_prints_and_exits_zero(self, tmp_path, monkeypatch, capsys):
        from sap_cluster_checks import cli

        update_calls = []
        monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
        monkeypatch.setattr(
            cli, "check_for_updates", lambda script_dir: update_calls.append(script_dir)
        )
        monkeypatch.setattr(sys, "argv", ["p", "--guide", "--config-dir", str(tmp_path)])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        # M5/M2-3: doc-only actions do not reach for the network - the
        # update check runs on the run path only
        assert update_calls == []
        assert len(capsys.readouterr().out) > 0

    def test_install_without_config_shows_static_guide(self, tmp_path, monkeypatch, capsys):
        from sap_cluster_checks import cli

        monkeypatch.setattr(sys, "argv", ["p", "--install", "--config-dir", str(tmp_path)])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        assert "INSTALLATION GUIDE" in capsys.readouterr().out

    def test_install_with_config_shows_dynamic_guide(self, tmp_path, monkeypatch, capsys):
        from sap_cluster_checks import cli
        from sap_cluster_checks.lib.install_checks import make_status_dict

        _write_config(tmp_path, nodes={"n1": {"preferred_method": "ssh"}})
        canned = make_status_dict("n1", "ssh")
        monkeypatch.setattr(
            cli.ClusterHealthCheck,
            "check_install_status",
            lambda self, node=None, method="ssh", user=None: canned,
        )
        monkeypatch.setattr(sys, "argv", ["p", "--install", "--config-dir", str(tmp_path)])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        assert "Current Installation Status" in capsys.readouterr().out

    def test_install_with_corrupt_config_falls_back_to_static_guide(
        self, tmp_path, monkeypatch, capsys
    ):
        from sap_cluster_checks import cli

        (tmp_path / "cluster_access_config.yaml").write_text("a: [1,")
        monkeypatch.setattr(sys, "argv", ["p", "--install", "--config-dir", str(tmp_path)])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        assert "INSTALLATION GUIDE" in capsys.readouterr().out


class TestSuggestAuto:
    def test_auto_without_status_file_exits_one(self, tmp_path, monkeypatch, capsys):
        from sap_cluster_checks import cli

        monkeypatch.setattr(sys, "argv", ["p", "--suggest", "--config-dir", str(tmp_path)])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 1
        assert "No previous run found" in capsys.readouterr().out

    def test_auto_with_corrupt_status_exits_one(self, tmp_path, monkeypatch, capsys):
        from sap_cluster_checks import cli

        (tmp_path / "last_run_status.yaml").write_text("failed: [1,")
        monkeypatch.setattr(sys, "argv", ["p", "--suggest", "--config-dir", str(tmp_path)])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 1
        assert "corrupt" in capsys.readouterr().err

    def test_auto_with_packages_missing_shows_install_guide(self, tmp_path, monkeypatch, capsys):
        from sap_cluster_checks import cli

        (tmp_path / "last_run_status.yaml").write_text("failed_steps: [config]\n")
        (tmp_path / "20261214_101500_clu.yaml").write_text(
            yaml.dump({"results": [{"message": "package not found: pcs"}]})
        )
        monkeypatch.setattr(sys, "argv", ["p", "--suggest", "--config-dir", str(tmp_path)])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        out = capsys.readouterr().out
        assert "Cluster packages not installed!" in out
        assert "INSTALLATION GUIDE" in out, "packages missing must reroute to the install guide"

    def test_auto_skips_steps_and_reports_others(self, tmp_path, monkeypatch, capsys):
        from sap_cluster_checks import cli

        (tmp_path / "last_run_status.yaml").write_text("failed_steps: [config, pacemaker, sap]\n")
        monkeypatch.setattr(
            sys,
            "argv",
            ["p", "--suggest", "--suggest-skip", "config", "--config-dir", str(tmp_path)],
        )
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        out = capsys.readouterr().out
        assert "Skipping: config" in out
        assert "First failing step: pacemaker" in out
        assert "Other failing steps: sap" in out

    def test_auto_nothing_left_after_skip_exits_zero(self, tmp_path, monkeypatch, capsys):
        from sap_cluster_checks import cli

        (tmp_path / "last_run_status.yaml").write_text("failed_steps: [config]\n")
        monkeypatch.setattr(
            sys,
            "argv",
            ["p", "--suggest", "--suggest-skip", "config", "--config-dir", str(tmp_path)],
        )
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        out = capsys.readouterr().out
        assert "No failing steps found!" in out

    def test_suggest_install_corrupt_config_falls_back_to_static(
        self, tmp_path, monkeypatch, capsys
    ):
        from sap_cluster_checks import cli

        (tmp_path / "cluster_access_config.yaml").write_text("a: [1,")
        monkeypatch.setattr(
            sys, "argv", ["p", "--suggest", "install", "--config-dir", str(tmp_path)]
        )
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        assert "INSTALLATION GUIDE" in capsys.readouterr().out

    def test_auto_with_unreadable_report_falls_through_to_step(self, tmp_path, monkeypatch, capsys):
        from sap_cluster_checks import cli

        (tmp_path / "last_run_status.yaml").write_text("failed_steps: [config]\n")
        # a directory in the report list makes open() fail mid-probe -
        # the packages-missing pre-check must swallow it and continue
        monkeypatch.setattr(
            "sap_cluster_checks.report_generator.find_analysis_yamls",
            lambda config_dir: [tmp_path],
        )
        monkeypatch.setattr(sys, "argv", ["p", "--suggest", "--config-dir", str(tmp_path)])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        assert "First failing step: config" in capsys.readouterr().out


class TestFetchSosreportsDispatch:
    def _patch_fetch(self, monkeypatch, cli, ret=2):
        calls = []

        def fake(config_path, cluster_name=None, nodes=None, auto_create=False):
            calls.append((cluster_name, nodes, auto_create))
            return ret

        monkeypatch.setattr(cli, "fetch_sosreports", fake)
        return calls

    def test_with_cluster_flag_fetches_cluster(self, tmp_path, monkeypatch):
        from sap_cluster_checks import cli

        calls = self._patch_fetch(monkeypatch, cli)
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "p",
                "-C",
                "clu1",
                "--fetch-sosreports",
                "--create-sosreports",
                "--config-dir",
                str(tmp_path),
            ],
        )
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        assert calls == [("clu1", None, True)]

    def test_without_args_or_cluster_errors(self, tmp_path, monkeypatch, capsys):
        from sap_cluster_checks import cli

        monkeypatch.setattr(sys, "argv", ["p", "--fetch-sosreports", "--config-dir", str(tmp_path)])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 1
        assert "specify a cluster name" in capsys.readouterr().out

    def test_single_arg_matching_cluster_uses_cluster(self, tmp_path, monkeypatch):
        from sap_cluster_checks import cli

        _write_config(tmp_path, clusters={"clu1": {"nodes": ["n1"]}})
        calls = self._patch_fetch(monkeypatch, cli)
        monkeypatch.setattr(
            sys, "argv", ["p", "--fetch-sosreports", "clu1", "--config-dir", str(tmp_path)]
        )
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        assert calls == [("clu1", None, False)]

    def test_single_arg_not_a_cluster_is_a_node(self, tmp_path, monkeypatch):
        from sap_cluster_checks import cli

        _write_config(tmp_path, clusters={"clu1": {"nodes": ["n1"]}})
        calls = self._patch_fetch(monkeypatch, cli)
        monkeypatch.setattr(
            sys, "argv", ["p", "--fetch-sosreports", "n9", "--config-dir", str(tmp_path)]
        )
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        assert calls == [(None, ["n9"], False)]

    def test_single_arg_without_config_is_a_node(self, tmp_path, monkeypatch):
        from sap_cluster_checks import cli

        calls = self._patch_fetch(monkeypatch, cli)
        monkeypatch.setattr(
            sys, "argv", ["p", "--fetch-sosreports", "n9", "--config-dir", str(tmp_path)]
        )
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        assert calls == [(None, ["n9"], False)]

    def test_multiple_args_are_nodes(self, tmp_path, monkeypatch):
        from sap_cluster_checks import cli

        calls = self._patch_fetch(monkeypatch, cli)
        monkeypatch.setattr(
            sys, "argv", ["p", "--fetch-sosreports", "n1", "n2", "--config-dir", str(tmp_path)]
        )
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        assert calls == [(None, ["n1", "n2"], False)]

    def test_failed_download_exits_one(self, tmp_path, monkeypatch):
        from sap_cluster_checks import cli

        self._patch_fetch(monkeypatch, cli, ret=0)
        monkeypatch.setattr(
            sys, "argv", ["p", "-C", "clu1", "--fetch-sosreports", "--config-dir", str(tmp_path)]
        )
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 1


class TestCollectSosreports:
    def test_collect_downloaded_exits_zero(self, tmp_path, monkeypatch):
        from sap_cluster_checks import cli

        calls = {}
        monkeypatch.setattr(
            cli, "create_and_fetch_sosreports", lambda **kw: calls.update(kw) or True
        )
        monkeypatch.setattr(
            sys, "argv", ["p", "--collect-sosreports", "seednode", "--config-dir", str(tmp_path)]
        )
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        assert calls["seed_node"] == "seednode"

    def test_collect_nothing_downloaded_exits_one(self, tmp_path, monkeypatch):
        from sap_cluster_checks import cli

        monkeypatch.setattr(cli, "create_and_fetch_sosreports", lambda **kw: False)
        monkeypatch.setattr(
            sys, "argv", ["p", "--collect-sosreports", "seednode", "--config-dir", str(tmp_path)]
        )
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 1


class TestInteractiveStartupDispatch:
    def _run(self, tmp_path, monkeypatch, nodes, should_continue=True):
        from sap_cluster_checks import cli

        seen = {}

        def fake_run(self, force_rediscover=False, skip_steps=None):
            seen["instance"] = self
            return 0

        monkeypatch.setattr(cli.ClusterHealthCheck, "run_all_checks", fake_run)
        monkeypatch.setattr(
            cli, "interactive_startup", lambda config_path: (nodes, should_continue)
        )
        monkeypatch.setattr(
            sys, "argv", ["p", "--config-dir", str(tmp_path), "--no-pdf", "--no-update-check"]
        )
        with pytest.raises(SystemExit) as exc:
            cli.main()
        return exc.value.code, seen.get("instance")

    def test_quit_at_startup_exits_zero(self, tmp_path, monkeypatch):
        code, instance = self._run(tmp_path, monkeypatch, None, should_continue=False)
        assert code == 0
        assert instance is None, "no health check is built when the user quits"

    def test_local_choice_sets_local_mode(self, tmp_path, monkeypatch):
        code, instance = self._run(tmp_path, monkeypatch, ["local"])
        assert code == 0
        assert instance.local_mode is True

    def test_host_list_becomes_temp_hosts_file(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "sap_cluster_checks.lib.utils.write_temp_hosts_file",
            lambda hosts: f"/tmp/fake_{hosts[0]}.txt",
        )
        code, instance = self._run(tmp_path, monkeypatch, ["n1", "n2"])
        assert code == 0
        assert instance.hosts_file == "/tmp/fake_n1.txt"


class TestConfigAndRulesActions:
    def test_show_config_dispatches_with_config_only(self, tmp_path, monkeypatch):
        from sap_cluster_checks import cli

        calls = []
        monkeypatch.setattr(
            cli,
            "show_config",
            lambda config_path, cluster_or_node=None, config_only=False: calls.append(
                (config_path, cluster_or_node, config_only)
            ),
        )
        monkeypatch.setattr(sys, "argv", ["p", "--show-config", "--config-dir", str(tmp_path)])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        assert calls[0][1] is None
        assert calls[0][2] is True, "the CLI dispatch must force config_only"

    def test_delete_reports_restarts_process(self, tmp_path, monkeypatch):
        from sap_cluster_checks import cli

        calls = []
        monkeypatch.setattr(cli, "delete_config", lambda config_path: calls.append(config_path))
        monkeypatch.setattr(
            "sap_cluster_checks.lib.utils.restart_process_without_flags",
            lambda flags=(): (_ for _ in ()).throw(SystemExit(99)),
        )
        monkeypatch.setattr(sys, "argv", ["p", "--delete-reports", "--config-dir", str(tmp_path)])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 99
        assert calls == [tmp_path / "cluster_access_config.yaml"]

    def test_list_rules_prints_rule_table_in_process(self, tmp_path, monkeypatch, capsys):
        from sap_cluster_checks import cli

        monkeypatch.setattr(sys, "argv", ["p", "--list-rules", "--config-dir", str(tmp_path)])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        out = capsys.readouterr().out
        assert "Available Health Check Rules" in out
        assert "Total:" in out
        assert "CHK_" in out


class TestRunFlowPaths:
    """The tail of main(): PDF handling, env wiring, exits, menu loop."""

    def _run_local(self, tmp_path, monkeypatch, extra):
        from sap_cluster_checks import cli

        monkeypatch.setattr(
            sys,
            "argv",
            ["p", "--config-dir", str(tmp_path), "-l", "--no-update-check", *extra],
        )
        return cli

    def test_missing_pdf_packages_inform_and_disable_pdf(self, tmp_path, monkeypatch, capsys):
        from sap_cluster_checks import cli

        monkeypatch.setattr("sap_cluster_checks.report_generator.is_pdf_available", lambda: False)
        seen = {}
        monkeypatch.setattr(
            cli.ClusterHealthCheck,
            "run_all_checks",
            lambda self, force_rediscover=False, skip_steps=None: (
                seen.update(generate_pdf=self.generate_pdf) or 0
            ),
        )
        self._run_local(tmp_path, monkeypatch, [])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        assert "[INFO] PDF report cannot be created" in capsys.readouterr().out
        assert seen["generate_pdf"] is False

    def test_reuse_config_sets_env_var(self, tmp_path, monkeypatch):
        from sap_cluster_checks import cli

        # monkeypatch must OWN the variable for the whole test: main()
        # writes os.environ directly, and delenv(raising=False) registers
        # no undo when the variable is absent - the value leaked into
        # every later test in the process (observed in CI). setenv
        # records the previous state, so teardown always restores it.
        monkeypatch.setenv("SAP_HA_CHECK_REUSE_CONFIG", "")
        monkeypatch.setattr(
            cli.ClusterHealthCheck,
            "run_all_checks",
            lambda self, force_rediscover=False, skip_steps=None: 0,
        )
        self._run_local(tmp_path, monkeypatch, ["--reuse-config", "--no-pdf"])
        with pytest.raises(SystemExit):
            cli.main()
        assert os.environ.get("SAP_HA_CHECK_REUSE_CONFIG") == "1"

    def test_access_only_runs_discovery_step_only(self, tmp_path, monkeypatch, capsys):
        from sap_cluster_checks import cli

        calls = []
        monkeypatch.setattr(
            cli.ClusterHealthCheck,
            "step_access_discovery",
            lambda self, force=False: calls.append(force) or True,
        )
        self._run_local(tmp_path, monkeypatch, ["--access-only", "--no-pdf"])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        assert calls == [False]
        assert "SAP Pacemaker Cluster Health Check Tool" in capsys.readouterr().out

    def test_healthy_run_opens_pdf_and_says_goodbye(self, tmp_path, monkeypatch, capsys):
        from sap_cluster_checks import cli

        monkeypatch.setattr("sap_cluster_checks.report_generator.is_pdf_available", lambda: True)
        monkeypatch.setattr(
            cli.ClusterHealthCheck,
            "run_all_checks",
            lambda self, force_rediscover=False, skip_steps=None: (
                setattr(self, "last_pdf_file", "/tmp/opencode/report.pdf"),
                0,
            )[1],
        )
        opened = []
        monkeypatch.setattr(cli, "_open_pdf_if_possible", lambda pdf: opened.append(pdf))
        self._run_local(tmp_path, monkeypatch, [])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        assert opened == ["/tmp/opencode/report.pdf"]
        assert "Goodbye!" in capsys.readouterr().out

    def test_keyboard_interrupt_during_check_exits_130(self, tmp_path, monkeypatch, capsys):
        from sap_cluster_checks import cli

        def interrupt(self, force_rediscover=False, skip_steps=None):
            raise KeyboardInterrupt

        monkeypatch.setattr(cli.ClusterHealthCheck, "run_all_checks", interrupt)
        self._run_local(tmp_path, monkeypatch, ["--no-pdf"])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 130
        assert "[INTERRUPTED]" in capsys.readouterr().out

    def test_issues_run_enters_menu_loop_and_uses_its_exit_code(self, tmp_path, monkeypatch):
        from sap_cluster_checks import cli

        monkeypatch.setattr(
            cli.ClusterHealthCheck,
            "run_all_checks",
            lambda self, force_rediscover=False, skip_steps=None: 1,
        )
        monkeypatch.setattr(cli, "run_menu_loop", lambda ctx: 7)
        self._run_local(tmp_path, monkeypatch, ["--no-pdf"])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 7

    def test_menu_loop_builds_new_check_without_local_mode(self, tmp_path, monkeypatch):
        from sap_cluster_checks import cli

        monkeypatch.setattr(
            cli.ClusterHealthCheck,
            "run_all_checks",
            lambda self, force_rediscover=False, skip_steps=None: 1,
        )
        made = {}

        def fake_menu(ctx):
            new_check = ctx.new_check(None)
            made["local_mode"] = new_check.local_mode
            made["config_dir"] = new_check.config_dir
            return 0

        monkeypatch.setattr(cli, "run_menu_loop", fake_menu)
        self._run_local(tmp_path, monkeypatch, ["--no-pdf"])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        assert made["local_mode"] is False, "menu re-checks force rediscovery without local mode"
        assert made["config_dir"] == tmp_path

    def test_keyboard_interrupt_in_menu_exits_130(self, tmp_path, monkeypatch, capsys):
        from sap_cluster_checks import cli

        monkeypatch.setattr(
            cli.ClusterHealthCheck,
            "run_all_checks",
            lambda self, force_rediscover=False, skip_steps=None: 1,
        )

        def interrupt(ctx):
            raise KeyboardInterrupt

        monkeypatch.setattr(cli, "run_menu_loop", interrupt)
        self._run_local(tmp_path, monkeypatch, ["--no-pdf"])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 130

    def test_debug_flow_prints_temp_hosts_path(self, tmp_path, monkeypatch, capsys, caplog):
        import logging

        from sap_cluster_checks import cli

        monkeypatch.setattr(cli, "interactive_startup", lambda config_path: (["n1", "n2"], True))
        monkeypatch.setattr(
            "sap_cluster_checks.lib.utils.write_temp_hosts_file",
            lambda hosts: "/tmp/fake_hosts.txt",
        )
        seen = {}
        monkeypatch.setattr(
            cli.ClusterHealthCheck,
            "run_all_checks",
            lambda self, force_rediscover=False, skip_steps=None: (
                seen.update(debug=self.debug, verbosity=self.verbosity) or 0
            ),
        )
        monkeypatch.setattr(
            sys,
            "argv",
            ["p", "--config-dir", str(tmp_path), "--debug", "--no-pdf", "--no-update-check"],
        )
        with caplog.at_level(logging.DEBUG, logger="sap_cluster_checks.cli"):
            with pytest.raises(SystemExit) as exc:
                cli.main()
        assert exc.value.code == 0
        out = capsys.readouterr().out
        assert "[DEBUG]" not in out, "diagnostics must not pollute the stdout report flow"
        assert "Created temp hosts file: /tmp/fake_hosts.txt" in caplog.text
        assert "Hosts: n1, n2" in caplog.text
        assert seen["debug"] is True, "--debug must force verbosity 3"
        assert seen["verbosity"] == 3

    def test_missing_pdf_packages_lists_them(self, tmp_path, monkeypatch, capsys):
        from sap_cluster_checks import cli

        # make the probe imports fail without uninstalling anything:
        # a None entry in sys.modules makes __import__ raise ImportError
        monkeypatch.setitem(sys.modules, "fpdf", None)
        monkeypatch.setattr("sap_cluster_checks.report_generator.is_pdf_available", lambda: False)
        monkeypatch.setattr(
            cli.ClusterHealthCheck,
            "run_all_checks",
            lambda self, force_rediscover=False, skip_steps=None: 0,
        )
        self._run_local(tmp_path, monkeypatch, [])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        out = capsys.readouterr().out
        assert "Required (for PDF):   fpdf2" in out
        # M2: no phantom recommendations - PyYAML is a hard dependency
        # (cannot be missing here) and paramiko is never imported by the
        # tool at all
        assert "Recommended" not in out
        assert "pip install fpdf2" in out


class TestVerbosityLogLevels:
    def test_verbose_info_level(self, tmp_path, monkeypatch):
        from sap_cluster_checks import cli

        monkeypatch.setattr(sys, "argv", ["p", "--list-steps", "-v", "--config-dir", str(tmp_path)])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0

    def test_debug_flag_sets_debug_level(self, tmp_path, monkeypatch):
        from sap_cluster_checks import cli

        monkeypatch.setattr(
            sys, "argv", ["p", "--list-steps", "--debug", "--config-dir", str(tmp_path)]
        )
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0


class TestCronMode:
    """--cron: non-interactive scheduled runs (no menu, no PDF viewer,
    no update check, never prompts) plus the drift report."""

    def _argv(self, tmp_path, *extra):
        return ["p", "--config-dir", str(tmp_path), "--no-pdf", "--no-update-check", *extra]

    def test_cron_without_nodes_refuses_to_prompt(self, tmp_path, monkeypatch, capsys):
        from sap_cluster_checks import cli

        monkeypatch.setattr(sys, "argv", self._argv(tmp_path, "--cron"))
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 2
        assert "--cron is non-interactive" in capsys.readouterr().err

    def test_cron_skips_menu_and_exits_with_run_code(self, tmp_path, monkeypatch):
        from sap_cluster_checks import cli

        monkeypatch.setattr(
            cli.ClusterHealthCheck,
            "run_all_checks",
            lambda self, force_rediscover=False, skip_steps=None: 1,
        )

        def menu_must_not_run(ctx):
            raise AssertionError("the interactive menu must not run in --cron mode")

        monkeypatch.setattr(cli, "run_menu_loop", menu_must_not_run)
        monkeypatch.setattr(sys, "argv", self._argv(tmp_path, "--cron", "-l"))
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 1

    def test_cron_suppresses_pdf_auto_open(self, tmp_path, monkeypatch):
        from sap_cluster_checks import cli

        monkeypatch.setattr("sap_cluster_checks.report_generator.is_pdf_available", lambda: True)
        monkeypatch.setattr(
            cli.ClusterHealthCheck,
            "run_all_checks",
            lambda self, force_rediscover=False, skip_steps=None: (
                setattr(self, "last_pdf_file", "/tmp/opencode/report.pdf"),
                0,
            )[1],
        )
        opened = []
        monkeypatch.setattr(cli, "_open_pdf_if_possible", lambda pdf: opened.append(pdf))
        argv = self._argv(tmp_path, "--cron", "-l")
        argv.remove("--no-pdf")  # cron keeps explicit PDF settings: no --no-pdf here
        monkeypatch.setattr(sys, "argv", argv)
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        assert opened == [], "a scheduled run must not open a PDF viewer"

    def test_cron_skips_update_check_even_on_a_tty(self, tmp_path, monkeypatch):
        from sap_cluster_checks import cli

        calls = []
        monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
        monkeypatch.setattr(cli, "check_for_updates", lambda script_dir: calls.append(script_dir))
        monkeypatch.setattr(
            cli.ClusterHealthCheck,
            "run_all_checks",
            lambda self, force_rediscover=False, skip_steps=None: 0,
        )
        monkeypatch.setattr(sys, "argv", self._argv(tmp_path, "--cron", "-l"))
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        assert calls == [], "--cron never reaches for the network"

    def test_cron_first_run_reports_baseline(self, tmp_path, monkeypatch, capsys):
        from sap_cluster_checks import cli

        monkeypatch.setattr(
            cli.ClusterHealthCheck,
            "run_all_checks",
            lambda self, force_rediscover=False, skip_steps=None: (
                setattr(
                    self,
                    "last_report_yaml",
                    tmp_path / "20261214_063000_clu1.yaml",
                ),
                1,
            )[1],
        )
        (tmp_path / "20261214_063000_clu1.yaml").write_text(
            "results: []\ntimestamp: '2026-12-14T06:30:00'\n"
        )
        monkeypatch.setattr(sys, "argv", self._argv(tmp_path, "--cron", "-l"))
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 1
        out = capsys.readouterr().out
        assert "Changes since last run" in out
        assert "First scheduled run" in out


def capsys_stderr():
    import contextlib
    import io

    buf = io.StringIO()
    with contextlib.redirect_stderr(buf):
        pass
    return ""


class TestActionTable:
    """M2-3: the action table replaces main()'s if-chain; the
    interactive fallback is structural (no action matched and no run
    input), so the 14-clause whitelist is gone."""

    def test_doc_only_actions_skip_the_update_check(self, tmp_path, monkeypatch):
        import sys as _sys

        from sap_cluster_checks import cli

        calls = []
        monkeypatch.setattr(_sys.stdin, "isatty", lambda: True)
        monkeypatch.setattr(cli, "check_for_updates", lambda d: calls.append(d))
        for argv in (
            ["p", "--describe", "--config-dir", str(tmp_path)],
            ["p", "--list-steps"],
            ["p", "--list-rules"],
        ):
            monkeypatch.setattr(_sys, "argv", argv)
            with pytest.raises(SystemExit) as exc:
                cli.main()
            assert exc.value.code == 0
        assert calls == []

    def test_new_table_actions_never_prompt(self):
        """Every table predicate exempts its action from the interactive
        startup: unknown combinations of two actions still dispatch the
        FIRST one in table order (usage continues, others exit).

        S-2 (re-review 2026-12-17): intentional SOURCE pin - it asserts
        the removal of the old 'no_input_specified' whitelist, and
        absence of a code path cannot be behavior-tested. The refusal
        behavior itself is covered by test_cron_without_input_still_refuses."""
        import inspect

        from sap_cluster_checks import cli

        src = inspect.getsource(cli)
        assert "_ACTIONS = (" in src
        assert "no_input_specified" not in src, "the whitelist is gone"

    def test_cron_without_input_still_refuses(self, tmp_path, monkeypatch, capsys):
        from sap_cluster_checks import cli

        monkeypatch.setattr(sys, "argv", ["p", "--cron", "--config-dir", str(tmp_path)])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 2
        assert "non-interactive" in capsys.readouterr().err


def test_reset_run_state_clears_report_paths(tmp_path):
    """F16 (external audit 2026-12-16): the report paths belong to the
    run - a rerun that aborts before the report step left run 1's paths
    in place, and the menu rendered stale data as current."""
    from sap_cluster_checks.cli import ClusterHealthCheck

    check = ClusterHealthCheck(config_dir=str(tmp_path))
    check.last_pdf_file = "/old/report.pdf"
    check.last_report_yaml = "/old/report.yaml"
    check.reset_run_state()
    assert check.last_pdf_file is None
    assert check.last_report_yaml is None
