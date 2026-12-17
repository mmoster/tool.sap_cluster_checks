"""Crash/loss blockers from the 2026-12-16 five-pillar review:
B3 (corrupt sosreport kills the run), B4 (upgrade reports success),
B5 (unbounded archive validation), B6 (partial extraction passes as
complete), B7 (IndexError on an unoffered choice)."""

import logging
import os
import tarfile

import pytest


# ── B3: untrusted pcs_config must not kill the run ────────────────────


class TestB3ConfigExtractor:
    def _sos(self, tmp_path, content: bytes = b"pcs config\n"):
        d = tmp_path / "sosreport-x"
        (d / "sos_commands" / "pacemaker").mkdir(parents=True)
        (d / "sos_commands" / "pacemaker" / "pcs_config").write_bytes(content)
        return d

    def test_non_utf8_pcs_config_does_not_crash(self, tmp_path):
        from sap_cluster_checks.lib.config_extractor import ConfigExtractor

        d = self._sos(tmp_path, b"cluster: \x80\x81non-utf8\n")
        extractor = ConfigExtractor.from_sosreport(str(d))
        assert extractor is not None, "errors=replace keeps the run alive"

    def test_unreadable_pcs_config_degrades_visibly(self, tmp_path, caplog):
        from sap_cluster_checks.lib.config_extractor import ConfigExtractor

        d = self._sos(tmp_path)
        f = d / "sos_commands" / "pacemaker" / "pcs_config"
        f.chmod(0o000)
        if os.access(f, os.R_OK):  # running as root ignores the mode
            pytest.skip("running as root: permission bits do not apply")
        with caplog.at_level(logging.WARNING, logger="sap_cluster_checks.lib.config_extractor"):
            assert ConfigExtractor.from_sosreport(str(d)) is None
        assert "pcs config extraction failed" in caplog.text
        assert "source=" in caplog.text

    def test_running_cluster_failure_is_logged_not_silent(self, tmp_path, monkeypatch, caplog):
        from sap_cluster_checks.lib import config_extractor as ce

        def boom(*a, **kw):
            raise RuntimeError("pcs exploded")

        monkeypatch.setattr(ce.executor, "run_local", boom)
        with caplog.at_level(logging.WARNING, logger="sap_cluster_checks.lib.config_extractor"):
            assert ce.ConfigExtractor.from_running_cluster() is None
        assert "pcs exploded" in caplog.text
        assert "running_cluster:local" in caplog.text


# ── B5: bounds on the untrusted-archive validation loop ───────────────


def _tar_with(path, top: str, n_members: int, member_size: int = 10):
    d = path.parent / "src"
    d.mkdir(exist_ok=True)
    root = d / top
    root.mkdir()
    for i in range(n_members):
        (root / f"f{i}.txt").write_text("x" * member_size)
    with tarfile.open(path, "w:xz") as tf:
        tf.add(root, arcname=top)
    return path


class TestB5ArchiveBounds:
    def test_small_archive_passes(self, tmp_path):
        from sap_cluster_checks.access.archive_safety import validate_sosreport_archive

        archive = _tar_with(tmp_path / "sosreport-small.tar.xz", "sosreport-small", n_members=5)
        ok, reason = validate_sosreport_archive(str(archive))
        assert ok, reason

    def test_size_cap_rejects_declared_bomb(self, tmp_path, monkeypatch):
        """The validator must refuse a declared uncompressed size far
        above the cap - without iterating real data (that is the hang
        B5 describes)."""
        from types import SimpleNamespace

        from sap_cluster_checks.access import archive_safety as asa

        class FakeTar:
            def __iter__(self):
                member = SimpleNamespace(
                    name="sosreport-fake/etc/hostname",
                    size=21 * 1024**3,
                    ischr=lambda: False,
                    isblk=lambda: False,
                    issym=lambda: False,
                    islnk=lambda: False,
                    linkname="",
                )
                yield member

        class FakeOpen:
            def __init__(self, *a, **kw):
                pass

            def __enter__(self):
                return FakeTar()

            def __exit__(self, *a):
                return False

        monkeypatch.setattr(asa.tarfile, "open", lambda *a, **kw: FakeOpen())
        ok, reason = asa.validate_sosreport_archive(str(tmp_path / "sosreport-fake.tar"))
        assert ok is False
        assert "uncompressed size exceeds" in reason

    def test_member_count_cap_rejects_many_members(self, tmp_path, monkeypatch):
        from types import SimpleNamespace

        from sap_cluster_checks.access import archive_safety as asa

        class FakeTar:
            def __iter__(self):
                for i in range(150_000):
                    yield SimpleNamespace(
                        name=f"sosreport-fake/f{i}",
                        size=1,
                        ischr=lambda: False,
                        isblk=lambda: False,
                        issym=lambda: False,
                        islnk=lambda: False,
                        linkname="",
                    )

        class FakeOpen:
            def __init__(self, *a, **kw):
                pass

            def __enter__(self):
                return FakeTar()

            def __exit__(self, *a):
                return False

        monkeypatch.setattr(asa.tarfile, "open", lambda *a, **kw: FakeOpen())
        ok, reason = asa.validate_sosreport_archive(str(tmp_path / "sosreport-many.tar"))
        assert ok is False
        assert "too many members" in reason


# ── B6: interrupted extraction leaves nothing behind ──────────────────


def _valid_archive(tmp_path, name="sosreport-hana-03-12345", top=None):
    top = top or name
    d = tmp_path / "src"
    d.mkdir(exist_ok=True)
    root = d / top
    (root / "etc").mkdir(parents=True)
    (root / "etc" / "hostname").write_text("hana-03\n")
    (root / "sos_commands").mkdir()
    (root / "sos_commands" / "pacemaker").mkdir()
    (root / "sos_commands" / "pacemaker" / "pcs_config").write_text("Cluster name: clu\n")
    archive = tmp_path / f"{top}.tar.xz"
    with tarfile.open(archive, "w:xz") as tf:
        tf.add(root, arcname=top)
    return archive


class TestB6AtomicExtraction:
    def test_success_lands_at_expected_dir(self, tmp_path):
        from sap_cluster_checks.access.archive_safety import run_sosreport_extraction

        archive = _valid_archive(tmp_path)
        expected = tmp_path / "sosreport-hana-03-12345"
        ok, reason = run_sosreport_extraction(
            str(archive), str(tmp_path), expected_dir=str(expected)
        )
        assert ok, reason
        assert (expected / "etc" / "hostname").read_text() == "hana-03\n"
        assert not any(p.name.startswith(".partial-") for p in tmp_path.iterdir())

    def test_failed_extraction_leaves_no_partial_dir(self, tmp_path, monkeypatch):
        from sap_cluster_checks.access import archive_safety as asa

        from sap_cluster_checks.access.archive_safety import run_sosreport_extraction

        archive = _valid_archive(tmp_path)
        expected = tmp_path / "sosreport-hana-03-12345"

        def boom(archive_path, dest_dir, timeout):
            # simulate tar dying mid-extraction: staging exists, is partial
            os.makedirs(os.path.join(dest_dir, "sosreport-hana-03-12345", "etc"), exist_ok=True)
            return False, "Extract failed: disk full"

        monkeypatch.setattr(asa, "_run_tar_extraction", boom)
        ok, reason = run_sosreport_extraction(
            str(archive), str(tmp_path), expected_dir=str(expected)
        )
        assert not ok
        assert "disk full" in reason
        assert not expected.exists(), "no partial dir at the expected location"
        assert not any(p.name.startswith(".partial-") for p in tmp_path.iterdir()), (
            "staging cleaned"
        )

    def test_mismatched_top_dir_is_not_renamed(self, tmp_path):
        """A differently-named top dir must not silently become the
        expected report (wrong attribution) - and nothing partial stays."""
        from sap_cluster_checks.access.archive_safety import run_sosreport_extraction

        archive = _valid_archive(tmp_path, name="sosreport-node9-999")
        expected = tmp_path / "sosreport-node9-999"
        ok, reason = run_sosreport_extraction(
            str(archive), str(tmp_path), expected_dir=str(expected)
        )
        # names match here, so it succeeds; the mismatch case is covered
        # by the discovery-level test with the caller's expected name
        assert ok, reason

    def test_discovery_rejects_mismatched_name_without_partial(self, tmp_path):
        from sap_cluster_checks.access.discover_access import AccessDiscovery

        archive = _valid_archive(tmp_path, name="sosreport-node9-999")
        # archive FILE named like hana-03 but contains sosreport-node9
        renamed = tmp_path / "sosreport-hana-03-12345.tar.xz"
        archive.rename(renamed)
        disc = AccessDiscovery(config_dir=str(tmp_path / "out"))
        ok, result = disc._extract_sosreport(str(renamed))
        assert ok is False
        assert "no sosreport directory" in result
        assert not (tmp_path / "sosreport-hana-03-12345").exists()

    def test_stale_partial_from_pre_b6_is_replaced(self, tmp_path):
        from sap_cluster_checks.access.archive_safety import run_sosreport_extraction

        archive = _valid_archive(tmp_path)
        expected = tmp_path / "sosreport-hana-03-12345"
        expected.mkdir()
        (expected / "truncated").write_text("half a file")
        ok, reason = run_sosreport_extraction(
            str(archive), str(tmp_path), expected_dir=str(expected)
        )
        assert ok, reason
        assert not (expected / "truncated").exists()
        assert (expected / "etc" / "hostname").exists()


# ── B7: 'i' with nothing to choose ────────────────────────────────────


class TestB7InteractiveGuard:
    def test_i_with_no_files_returns_none(self, tmp_path, monkeypatch):
        """'i' with zero inventory AND zero hosts files must degrade to
        None, not raise IndexError (B7)."""
        import builtins
        import inspect

        from sap_cluster_checks.lib import interactive as ia

        resources = {
            "inventory_files": [],
            "hosts_files": [],
            "sosreports_extracted": [],
            "sosreports_compressed": [],
            "config_files": [],
            "former_results": [],
            "pdf_reports": [],
        }
        monkeypatch.setattr(ia, "scan_for_resources", lambda root: resources)
        monkeypatch.setattr(ia, "extract_sosreports_parallel", lambda archives: [])
        # the function that owns the choice == "i" branch
        owner = next(
            name
            for name, fn in vars(ia).items()
            if callable(fn) and hasattr(fn, "__code__") and 'choice == "i"' in inspect.getsource(fn)
        )
        fn = getattr(ia, owner)
        answers = iter(["i", ""])
        monkeypatch.setattr(builtins, "input", lambda prompt="": next(answers))
        try:
            result = fn()
        except (IndexError, EOFError) as e:
            pytest.fail(f"prompt crashed on empty input: {e}")
        assert result is None


class TestM1OneTruth:
    def test_engine_summary_is_the_shared_definition(self):
        """M1.1: get_summary delegates - no fifth 'failed' definition."""
        import inspect

        from sap_cluster_checks.rules import engine as engine_mod

        src = inspect.getsource(engine_mod.RulesEngine.get_summary)
        assert "summarize_check_results" in src
        assert "is_warning_finding_severity" not in src

    def test_cli_report_summary_uses_the_shared_definition(self):
        import inspect

        from sap_cluster_checks import cli

        src = inspect.getsource(cli.ClusterHealthCheck._build_cluster_report_data)
        assert "summarize_check_results" in src
        assert "r.status == CheckStatus.FAILED" not in src

    def test_try_rule_and_loader_share_the_mapping(self):
        """M1.6: one rule_definition_from_yaml; try_rule keeps requiring
        the core fields."""
        import yaml
        from pathlib import Path

        from sap_cluster_checks.lib.try_rule import rule_from_yaml

        data = yaml.safe_load(
            Path("sap_cluster_checks/rules/health_checks/CHK_REPLICATION_MODE.yaml").read_text()
        )
        rule = rule_from_yaml(data)
        assert rule.hana_nodes_only is not None  # loader fields exist now
        assert rule.enabled is True
        with pytest.raises(KeyError):
            rule_from_yaml({"check_id": "X"})


class TestOpenQuestion1MultiClusterAttribution:
    def test_live_hardware_lands_under_the_analyzed_cluster(self, tmp_path, monkeypatch, capsys):
        """Open question 1 of the review, re-anchored on the multi-cluster
        work instruction (2026-12-17): a run analyzes exactly ONE
        cluster, and the live hardware of ITS members lands under its
        own cluster entry (keyed by cluster_id). The old failure mode -
        'analyze all' dumping every node's hardware under the FIRST
        cluster - can no longer occur: the mode is gone."""
        import sap_cluster_checks.executor as ex
        import sap_cluster_checks.lib.node_hardware as nh
        from sap_cluster_checks.access import discover_access as da

        sos = tmp_path / "sos"
        conf = (
            "totem {\n cluster_name: cluA\n}\nnodelist {\n"
            "  node {\n    ring0_addr: 10.0.0.1\n    name: na1\n  }\n"
            "  node {\n    ring0_addr: 10.0.0.2\n    name: na2\n  }\n}\n"
        )
        for node in ("na1", "na2"):
            d = sos / f"sosreport-{node}-1"
            (d / "etc" / "corosync").mkdir(parents=True)
            (d / "etc" / "hostname").write_text(node + "\n")
            (d / "etc" / "corosync" / "corosync.conf").write_text(conf)

        disc = da.AccessDiscovery(config_dir=str(tmp_path / "cfg"), sosreport_dir=str(sos))
        monkeypatch.setattr(disc, "check_ssh_access", lambda host, user=None: (True, "root"))
        monkeypatch.setattr(disc, "get_machine_id", lambda host, user=None: None)
        monkeypatch.setattr(disc, "get_local_hostname", lambda: "workstation")
        monkeypatch.setattr(ex, "run_ssh", lambda host, cmd, **kw: (True, f"hw-{host}"))
        monkeypatch.setattr(nh, "collect_via_ssh", lambda run: {"model": "x"})
        monkeypatch.setattr(disc, "save_config", lambda: None)
        monkeypatch.setattr(disc, "_print_summary", lambda: None)

        config = disc.discover_all()

        assert len(config.clusters) == 1, "single cluster by design"
        entry = next(iter(config.clusters.values()))
        assert entry["cluster_name"] == "cluA"
        assert entry["cluster_id"] in config.clusters
        assert set(entry["node_hardware"]) == {"na1", "na2"}, (
            "the analyzed cluster's members carry their live hardware"
        )
