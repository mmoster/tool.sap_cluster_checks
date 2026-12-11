"""Flow tests for lib/interactive.py: interactive_startup and run_usage_scan.

Every input() is faked with a scripted answer sequence; resource trees
and config files are synthetic. Extraction choices run against real
tar.xz archives (sosreport-shaped, so they pass the archive safety
gate) - continuation of the -u trust boundary coverage.
"""

import builtins
import shutil
import tarfile
from pathlib import Path

import yaml

from sap_cluster_checks.lib.interactive import interactive_startup, run_usage_scan


def _input(monkeypatch, answers):
    iterator = iter(answers)
    monkeypatch.setattr(builtins, "input", lambda *a, **k: next(iterator))


def _eof(monkeypatch):
    def eof(*a, **k):
        raise EOFError()

    monkeypatch.setattr(builtins, "input", eof)


def _write_config(config_path, nodes, clusters):
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(yaml.safe_dump({"nodes": nodes, "clusters": clusters}, sort_keys=True))


def _make_archive(tmp_path, name):
    """Real sosreport-shaped .tar.xz so the safety gate accepts it."""
    top = name[: -len(".tar.xz")]
    staging = tmp_path / "staging" / top
    (staging / "etc").mkdir(parents=True)
    (staging / "etc" / "hostname").write_text("hana-03\n")
    archive = tmp_path / name
    with tarfile.open(archive, "w:xz") as tf:
        tf.add(staging, arcname=top)
    shutil.rmtree(tmp_path / "staging")
    return archive


# --------------------------------------------------------------------------
# interactive_startup: first run (no config file)
# --------------------------------------------------------------------------


def test_startup_first_run_enter_defaults_to_local(tmp_path, monkeypatch):
    _input(monkeypatch, [""])
    assert interactive_startup(tmp_path / "config.yaml") == (["local"], True)


def test_startup_first_run_node_names(tmp_path, monkeypatch):
    _input(monkeypatch, ["hana01 hana02"])
    assert interactive_startup(tmp_path / "config.yaml") == (["hana01", "hana02"], True)


def test_startup_first_run_guide_then_nodes(tmp_path, monkeypatch, capsys):
    _input(monkeypatch, ["g", "hana01"])
    assert interactive_startup(tmp_path / "config.yaml") == (["hana01"], True)
    assert "SAP HANA" in capsys.readouterr().out  # guide was printed


def test_startup_first_run_tips_quit_eof(tmp_path, monkeypatch, capsys):
    config = tmp_path / "config.yaml"

    _input(monkeypatch, ["t"])
    assert interactive_startup(config) == (None, False)

    _input(monkeypatch, ["q"])
    assert interactive_startup(config) == (None, False)

    _eof(monkeypatch)
    assert interactive_startup(config) == (None, False)


# --------------------------------------------------------------------------
# interactive_startup: existing configuration
# --------------------------------------------------------------------------


def _single_cluster_config(config_path):
    _write_config(
        config_path,
        nodes={"n1": {"hostname": "n1"}, "n2": {"hostname": "n2"}},
        clusters={"s4h-cluster": {"nodes": ["n1", "n2"]}},
    )


def test_startup_single_cluster_continue(tmp_path, monkeypatch, capsys):
    config = tmp_path / "config.yaml"
    _single_cluster_config(config)

    _input(monkeypatch, [""])
    nodes, cont = interactive_startup(config)
    assert cont is True and sorted(nodes) == ["n1", "n2"]
    assert "Cluster: s4h-cluster" in capsys.readouterr().out


def test_startup_single_cluster_local_and_rename(tmp_path, monkeypatch):
    config = tmp_path / "config.yaml"
    _single_cluster_config(config)

    _input(monkeypatch, ["l"])
    assert interactive_startup(config) == (["local"], True)

    _input(monkeypatch, ["n9 n10"])
    assert interactive_startup(config) == (["n9", "n10"], True)


def test_startup_single_cluster_delete_config(tmp_path, monkeypatch, capsys):
    config = tmp_path / "config.yaml"
    _single_cluster_config(config)

    _input(monkeypatch, ["d"])
    assert interactive_startup(config) == (None, False)
    assert not config.exists()
    assert "Configuration deleted" in capsys.readouterr().out


def test_startup_single_cluster_no_config_file_continue_local(tmp_path, monkeypatch):
    """Config file missing despite nodes list -> Enter falls back to local."""
    config = tmp_path / "config.yaml"

    _input(monkeypatch, [""])
    # no config file: first-run path returns local anyway
    assert interactive_startup(config) == (["local"], True)


def test_startup_multi_cluster_selection(tmp_path, monkeypatch, capsys):
    config = tmp_path / "config.yaml"
    _write_config(
        config,
        nodes={"n1": {}, "n2": {}, "a1": {}, "a2": {}},
        clusters={
            "cluster-one": {"nodes": ["n1", "n2"]},
            "cluster-two": {"nodes": ["a1", "a2"]},
        },
    )

    _input(monkeypatch, ["2"])
    nodes, cont = interactive_startup(config)
    assert cont is True and sorted(nodes) == ["a1", "a2"]
    assert "Selected cluster: cluster-two" in capsys.readouterr().out

    _input(monkeypatch, ["a"])
    nodes, cont = interactive_startup(config)
    assert cont is True and sorted(nodes) == ["a1", "a2", "n1", "n2"]

    _input(monkeypatch, ["l"])
    assert interactive_startup(config) == (["local"], True)

    _input(monkeypatch, ["n7"])
    assert interactive_startup(config) == (["n7"], True)


def test_startup_multi_cluster_invalid_number(tmp_path, monkeypatch, capsys):
    config = tmp_path / "config.yaml"
    _write_config(
        config,
        nodes={"n1": {}, "a1": {}},
        clusters={
            "cluster-one": {"nodes": ["n1"]},
            "cluster-two": {"nodes": ["a1"]},
        },
    )

    _input(monkeypatch, ["9"])
    assert interactive_startup(config) == (None, False)
    assert "Invalid choice" in capsys.readouterr().out


def test_startup_multi_cluster_quit_and_delete(tmp_path, monkeypatch):
    config = tmp_path / "config.yaml"
    _write_config(
        config,
        nodes={"n1": {}, "a1": {}},
        clusters={"c1": {"nodes": ["n1"]}, "c2": {"nodes": ["a1"]}},
    )

    _input(monkeypatch, ["q"])
    assert interactive_startup(config) == (None, False)

    _input(monkeypatch, ["d"])
    assert interactive_startup(config) == (None, False)
    assert not config.exists()


def test_startup_unknown_cluster_bucket_shows_selection(tmp_path, monkeypatch):
    """Nodes that no configured cluster claims land in (unknown) - which
    triggers the selection menu, and Enter continues with all nodes."""
    config = tmp_path / "config.yaml"
    _write_config(
        config,
        nodes={"n1": {}, "orphan": {}},
        clusters={"c1": {"nodes": ["n1"]}},
    )

    _input(monkeypatch, [""])
    nodes, cont = interactive_startup(config)
    assert cont is True and sorted(nodes) == ["n1", "orphan"]


# --------------------------------------------------------------------------
# run_usage_scan
# --------------------------------------------------------------------------


def test_usage_scan_creates_missing_base_dir(tmp_path, monkeypatch, capsys):
    target = tmp_path / "newdir"
    _input(monkeypatch, ["q"])

    result = run_usage_scan(base_dir=str(target))
    assert result is None
    assert target.exists()
    assert "Creating directory" in capsys.readouterr().out


def test_usage_scan_empty_dir_options(tmp_path, monkeypatch, capsys):
    _input(monkeypatch, ["x"])  # unknown option
    assert run_usage_scan(base_dir=str(tmp_path)) is None
    out = capsys.readouterr().out
    assert "No resources found" in out
    assert "Unknown option: x" in out

    _input(monkeypatch, ["l"])
    assert run_usage_scan(base_dir=str(tmp_path)) == {"action": "local"}

    _eof(monkeypatch)
    assert run_usage_scan(base_dir=str(tmp_path)) is None


def test_usage_scan_help(tmp_path, monkeypatch, capsys):
    _input(monkeypatch, ["h"])
    assert run_usage_scan(base_dir=str(tmp_path)) is None
    assert "Quick Start Guide" in capsys.readouterr().out


def _seed_resources(tmp_path):
    _make_archive(tmp_path, "sosreport-a-1.tar.xz")
    extracted = tmp_path / "sosreport-b-2"
    (extracted / "etc").mkdir(parents=True)
    (extracted / "etc" / "hostname").write_text("hana-04\n")
    (tmp_path / "hosts.txt").write_text("hana-03\n")
    (tmp_path / "last_run_status.yaml").write_text("status: ok\n")
    (tmp_path / "cluster_access_config.yaml").write_text("clusters: {}\n")
    (tmp_path / "health_check_report_1.pdf").write_bytes(b"%PDF")
    return extracted


def test_usage_scan_full_menu_and_choices(tmp_path, monkeypatch, capsys):
    _seed_resources(tmp_path)

    _input(monkeypatch, ["s"])
    assert run_usage_scan(base_dir=str(tmp_path)) == {
        "action": "sosreport",
        "sosreport_dir": str(tmp_path),
    }
    out = capsys.readouterr().out
    assert "SOSreports (compressed):  1" in out
    assert "SOSreports (extracted):   1" in out
    assert "Former results:" in out
    assert "sosreport-b-2" in out

    _input(monkeypatch, ["i"])
    assert run_usage_scan(base_dir=str(tmp_path)) == {
        "action": "hosts_file",
        "hosts_file": str(tmp_path / "hosts.txt"),
    }

    _input(monkeypatch, ["c"])
    assert run_usage_scan(base_dir=str(tmp_path)) == {
        "action": "continue",
        "config_dir": str(tmp_path),
    }


def test_usage_scan_continue_without_config(tmp_path, monkeypatch, capsys):
    """'c' with no config file found (only former results) is declined."""
    (tmp_path / "last_run_status.yaml").write_text("status: ok\n")
    _input(monkeypatch, ["c"])
    assert run_usage_scan(base_dir=str(tmp_path)) is None
    assert "No existing configuration found" in capsys.readouterr().out


def test_usage_scan_extract_choice(tmp_path, monkeypatch, capsys):
    _make_archive(tmp_path, "sosreport-a-1.tar.xz")
    _input(monkeypatch, ["e"])

    result = run_usage_scan(base_dir=str(tmp_path))
    assert result == {"action": "sosreport", "sosreport_dir": str(tmp_path)}
    assert "Extracted 1 sosreports" in capsys.readouterr().out
    # The -u extraction ran through the archive safety gate and really
    # unpacked the archive
    assert (tmp_path / "sosreport-a-1" / "etc" / "hostname").exists()


def test_usage_scan_extract_finds_nothing_valid(tmp_path, monkeypatch, capsys):
    """A non-sosreport archive is scanned, rejected by the gate, and 'e'
    leads to 'No sosreports extracted'."""
    bad = tmp_path / "sosreport-random-9.tar.xz"
    with tarfile.open(bad, "w:xz") as tf:
        info = tarfile.TarInfo("randomdir/file")
        info.size = 3
        import io

        tf.addfile(info, io.BytesIO(b"abc"))

    _input(monkeypatch, ["e"])
    assert run_usage_scan(base_dir=str(tmp_path)) is None
    assert "No sosreports extracted" in capsys.readouterr().out


def test_usage_scan_delete_former_results(tmp_path, monkeypatch, capsys):
    extracted = _seed_resources(tmp_path)
    # E6: the delete option asks for confirmation first
    _input(monkeypatch, ["d", "y"])

    result = run_usage_scan(base_dir=str(tmp_path))
    # Deletion cleaned reports/config/pdf, then continued with the
    # extracted sosreport
    assert result == {"action": "sosreport", "sosreport_dir": str(tmp_path)}
    out = capsys.readouterr().out
    # last_run_status.yaml + cluster_access_config.yaml + the pdf = 3
    assert "Deleted 3 file(s)" in out
    assert not (tmp_path / "cluster_access_config.yaml").exists()
    assert not (tmp_path / "health_check_report_1.pdf").exists()
    assert extracted.exists()  # sosreports are never deleted by 'd'


def test_usage_scan_delete_then_manual_hosts(tmp_path, monkeypatch):
    (tmp_path / "last_run_status.yaml").write_text("status: ok\n")
    # E6: 'd' now asks for confirmation before deleting
    _input(monkeypatch, ["d", "y", "hana01 hana02"])

    result = run_usage_scan(base_dir=str(tmp_path))
    assert result == {"action": "hosts", "hosts": ["hana01", "hana02"]}


def test_usage_scan_fetch_with_seed_hosts(tmp_path, monkeypatch, capsys):
    _input(monkeypatch, ["f"])
    result = run_usage_scan(base_dir=str(tmp_path), seed_hosts=["hana-03"])
    assert result == {
        "action": "fetch_sosreports",
        "seed_node": "hana-03",
        "output_dir": str(tmp_path),
    }
    assert "Using hana-03" in capsys.readouterr().out

    # Default base dir ('.') carries no explicit output_dir
    import os

    _input(monkeypatch, ["f"])
    cwd = Path.cwd()
    os.chdir(tmp_path)
    try:
        result = run_usage_scan(seed_hosts=["hana-03"])
        assert result == {
            "action": "fetch_sosreports",
            "seed_node": "hana-03",
            "output_dir": None,
        }
    finally:
        os.chdir(cwd)


def test_usage_scan_fetch_prompts_for_host_without_seed(tmp_path, monkeypatch):
    _input(monkeypatch, ["f", "hana-05"])
    result = run_usage_scan(base_dir=str(tmp_path))
    assert result == {
        "action": "fetch_sosreports",
        "seed_node": "hana-05",
        "output_dir": str(tmp_path),
    }


def test_usage_scan_manual_hostname_entry(tmp_path, monkeypatch):
    _input(monkeypatch, ["n", "n9 n10"])
    assert run_usage_scan(base_dir=str(tmp_path)) == {
        "action": "hosts",
        "hosts": ["n9", "n10"],
    }

    _input(monkeypatch, ["n", ""])
    assert run_usage_scan(base_dir=str(tmp_path)) is None


def test_startup_single_cluster_tips_and_eof(tmp_path, monkeypatch):
    config = tmp_path / "config.yaml"
    _single_cluster_config(config)

    _input(monkeypatch, ["t"])
    assert interactive_startup(config) == (None, False)

    _eof(monkeypatch)
    assert interactive_startup(config) == (None, False)


def test_usage_scan_delete_continue_with_compressed(tmp_path, monkeypatch, capsys):
    """'d' with only compressed sosreports: extract (through the safety
    gate) and continue with the extracted directory."""
    _make_archive(tmp_path, "sosreport-a-1.tar.xz")
    (tmp_path / "last_run_status.yaml").write_text("status: ok\n")
    # E6: confirm the deletion prompt
    _input(monkeypatch, ["d", "y"])

    result = run_usage_scan(base_dir=str(tmp_path))
    assert result == {"action": "sosreport", "sosreport_dir": str(tmp_path)}
    assert (tmp_path / "sosreport-a-1" / "etc" / "hostname").exists()
    assert "Continuing with extracted sosreports" in capsys.readouterr().out


def test_usage_scan_analyze_extracts_compressed_first(tmp_path, monkeypatch):
    """'s' with only compressed sosreports extracts before analyzing."""
    _make_archive(tmp_path, "sosreport-a-1.tar.xz")
    _input(monkeypatch, ["s"])

    assert run_usage_scan(base_dir=str(tmp_path)) == {
        "action": "sosreport",
        "sosreport_dir": str(tmp_path),
    }
    assert (tmp_path / "sosreport-a-1" / "etc" / "hostname").exists()


def test_usage_scan_delete_option_requires_confirmation(tmp_path, monkeypatch, capsys):
    """E6 (Review Round 2): '-u' option d deleted every former result,
    config and PDF IMMEDIATELY - the post-run menu's delete asks
    [y/N]. Declining must keep the files and continue with the existing
    configuration."""
    _seed_resources(tmp_path)
    victims = [
        tmp_path / "last_run_status.yaml",
        tmp_path / "cluster_access_config.yaml",
        tmp_path / "health_check_report_1.pdf",
    ]

    # choose 'd', then decline (Enter = N)
    _input(monkeypatch, ["d", ""])
    result = run_usage_scan(base_dir=str(tmp_path))
    for f in victims:
        assert f.exists(), f"declining the delete prompt must keep {f.name}"
    assert result == {"action": "continue", "config_dir": str(tmp_path)}, (
        "declining falls back to the continue-with-config behavior"
    )
    out = capsys.readouterr().out
    # the fake input() does not echo the prompt, but the decline must
    # be explicit about keeping the files
    assert "Cancelled - keeping existing files" in out


def test_usage_scan_delete_option_confirmed_deletes(tmp_path, monkeypatch, capsys):
    _seed_resources(tmp_path)
    victims = [
        tmp_path / "last_run_status.yaml",
        tmp_path / "cluster_access_config.yaml",
        tmp_path / "health_check_report_1.pdf",
    ]

    _input(monkeypatch, ["d", "y"])
    run_usage_scan(base_dir=str(tmp_path))

    for f in victims:
        assert not f.exists(), f"confirmed delete must remove {f.name}"
    out = capsys.readouterr().out
    assert "Deleted" in out
