"""P4 (Review Round 2): scan_for_resources ran ~12 separate '**' glob
walks over the whole base dir (the 160-MB results/ workspace in the
worst case), and every glob descended INTO extracted sosreport trees -
hundreds of files per report, classified as nothing, twelve times over.

One os.walk classifies everything in a single pass and prunes the
sosreport subtrees (plus venv/.git/__pycache__). Behavioral note: an
archive nested INSIDE an extracted sosreport is that sosreport's own
packaging, not a user resource - it is no longer listed (the old '**'
globs found them).

C34 alignment: former_results also recognize the writer's analysis
YAML naming ('{YYYYMMDD_HHMMSS}_{cluster}.yaml') - the old scan only
globbed a legacy name the writer never wrote.
"""

from sap_cluster_checks.lib.utils import scan_for_resources


def _build_workspace(base):
    # top-level files
    (base / "20261211_101500_s4doc.yaml").write_text("results: []")
    (base / "20261211_101500_s4doc_config.yaml").write_text("clusters: {}")
    (base / "last_run_status.yaml").write_text("status: ok")
    (base / "cluster_access_config.yaml").write_text("clusters: {}")
    (base / "20261211_health_check_report_s4doc_1015.pdf").write_bytes(b"%PDF")
    (base / "hosts.txt").write_text("hana-03\n")
    (base / "custom_hosts.txt").write_text("hana-03\n")
    # nested dirs
    deep = base / "deep"
    deep.mkdir()
    (deep / "sosreport-hana-03-12345678-a.tar.xz").write_bytes(b"fake")
    extracted = deep / "sosreport-hana-03-12345678-b"
    (extracted / "etc").mkdir(parents=True)
    (extracted / "sos_commands").mkdir()
    (extracted / "etc" / "hostname").write_text("hana-03\n")
    # an archive nested INSIDE an extracted sosreport: the report's own
    # packaging - must NOT be listed as a user resource post-P4
    (extracted / "sosreport-inner-1.tar.gz").write_bytes(b"fake")
    # deep without etc/: not an extracted archive dir
    (deep / "sosreport-not-a-report").mkdir()
    # junk trees: pruned, never classified
    for junk in ("venv", ".git", "__pycache__"):
        j = base / junk
        j.mkdir()
        (j / "sosreport-junk-in-venv.tar.xz").write_bytes(b"fake")
    # ansible inventory
    ans = base / "deployment" / "ansible"
    ans.mkdir(parents=True)
    (ans / "hosts").write_text("hana-03\n")
    (base / "deployment" / "inventory.ini").write_text("hana-03\n")


def test_single_walk_classifies_everything(tmp_path):
    _build_workspace(tmp_path)
    res = scan_for_resources(base_dir=str(tmp_path))

    assert res["sosreports_compressed"] == [
        str(tmp_path / "deep" / "sosreport-hana-03-12345678-a.tar.xz")
    ]
    assert res["sosreports_extracted"] == [str(tmp_path / "deep" / "sosreport-hana-03-12345678-b")]
    assert sorted(res["hosts_files"]) == sorted(
        [str(tmp_path / "hosts.txt"), str(tmp_path / "custom_hosts.txt")]
    )
    assert str(tmp_path / "deployment" / "ansible" / "hosts") in res["inventory_files"]
    assert str(tmp_path / "deployment" / "inventory.ini") in res["inventory_files"]
    assert res["pdf_reports"] == [str(tmp_path / "20261211_health_check_report_s4doc_1015.pdf")]
    assert str(tmp_path / "cluster_access_config.yaml") in res["config_files"]
    # last_run_status + the writer-named analysis YAML are former
    # results; the _config.yaml snapshot is NOT
    assert str(tmp_path / "last_run_status.yaml") in res["former_results"]
    assert str(tmp_path / "20261211_101500_s4doc.yaml") in res["former_results"], (
        "C34 alignment: the writer names analyses "
        "{YYYYMMDD_HHMMSS}_{cluster}.yaml - the scan only globbed a "
        "legacy name the writer never wrote"
    )
    assert str(tmp_path / "20261211_101500_s4doc_config.yaml") not in res["former_results"]


def test_nested_archive_and_junk_trees_are_pruned(tmp_path):
    _build_workspace(tmp_path)
    res = scan_for_resources(base_dir=str(tmp_path))

    for path in res["sosreports_compressed"]:
        assert "sosreport-hana-03-12345678-b" not in path, (
            "an archive nested inside an extracted sosreport is the "
            "report's own packaging, not a user resource"
        )
        assert not any(part in ("venv", ".git", "__pycache__") for part in Path(path).parts), (
            "pruned junk trees classify nothing"
        )


def test_empty_and_missing_base_are_clean(tmp_path):
    # negative: a missing base dir and an empty dir classify nothing
    assert scan_for_resources(base_dir=str(tmp_path / "nope")) == {
        k: []
        for k in (
            "sosreports_compressed",
            "sosreports_extracted",
            "inventory_files",
            "hosts_files",
            "former_results",
            "config_files",
            "pdf_reports",
        )
    }
    empty = tmp_path / "empty"
    empty.mkdir()
    res = scan_for_resources(base_dir=str(empty))
    assert res == {
        k: []
        for k in (
            "sosreports_compressed",
            "sosreports_extracted",
            "inventory_files",
            "hosts_files",
            "former_results",
            "config_files",
            "pdf_reports",
        )
    }


from pathlib import Path  # noqa: E402
