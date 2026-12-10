"""Unit tests for lib/utils.py.

The extraction safety test pins the -u trust boundary: archives found
by the interactive usage scan must go through the same archive
validation as the -s path. check_for_updates runs against a real
temporary git repository (no mocks). Everything runs on tmp_path.
"""

import subprocess
import tarfile
from pathlib import Path

from tool.sap_cluster_checks.lib.utils import (
    check_for_updates,
    extract_sosreports_parallel,
    scan_for_resources,
)
import tool.sap_cluster_checks.lib.utils as utils_mod


def _make_archive(tmp_path, name, top_dir):
    """Write a real .tar.xz with the given top-level directory.
    The staging directory is removed afterwards: scan_for_resources()
    globs the whole tree and would otherwise find the staged copy."""
    import shutil

    staging = tmp_path / ("src-" + name)
    top = staging / top_dir
    (top / "etc").mkdir(parents=True)
    (top / "etc" / "hostname").write_text("hana-03\n")
    archive = tmp_path / name
    with tarfile.open(archive, "w:xz") as tf:
        tf.add(top, arcname=top_dir)
    shutil.rmtree(staging)
    return archive


def _make_traversal_archive(tmp_path, name):
    archive = tmp_path / name
    with tarfile.open(archive, "w:xz") as tf:
        info = tarfile.TarInfo("../escape")
        payload = b"gotcha"
        info.size = len(payload)
        import io

        tf.addfile(info, io.BytesIO(payload))
    return archive


# --------------------------------------------------------------------------
# scan_for_resources
# --------------------------------------------------------------------------


def test_scan_for_resources_finds_everything(tmp_path):
    # Compressed + extracted sosreports
    _make_archive(tmp_path, "sosreport-a-12345.tar.xz", "sosreport-a-12345")
    deep = tmp_path / "sub"
    deep.mkdir()
    extracted = deep / "sosreport-b-67890"
    (extracted / "etc").mkdir(parents=True)
    # Dir without etc/ does not count as extracted sosreport
    (tmp_path / "sosreport-not-a-report").mkdir()

    (tmp_path / "inventory.ini").write_text("[hana]\n")
    (tmp_path / "ansible").mkdir()
    (tmp_path / "ansible" / "hosts").write_text("hana-03\n")
    (tmp_path / "cluster_hosts.txt").write_text("hana-03\n")
    (tmp_path / "health_check_report_20261210.yaml").write_text("results: []\n")
    (tmp_path / "last_run_status.yaml").write_text("status: ok\n")
    (tmp_path / "cluster_access_config.yaml").write_text("clusters: {}\n")
    (tmp_path / "report_health_check_report_20261210.pdf").write_bytes(b"%PDF")

    resources = scan_for_resources(str(tmp_path))

    assert resources["sosreports_compressed"] == [str(tmp_path / "sosreport-a-12345.tar.xz")]
    assert resources["sosreports_extracted"] == [str(extracted)]
    assert len(resources["inventory_files"]) == 2
    assert resources["hosts_files"] == [str(tmp_path / "cluster_hosts.txt")]
    assert len(resources["former_results"]) == 2
    assert resources["config_files"] == [str(tmp_path / "cluster_access_config.yaml")]
    assert len(resources["pdf_reports"]) == 1
    # Every list is sorted and deduplicated
    for values in resources.values():
        assert values == sorted(set(values))


def test_scan_for_resources_empty_dir(tmp_path):
    resources = scan_for_resources(str(tmp_path))
    assert resources == {key: [] for key in resources}


# --------------------------------------------------------------------------
# extract_sosreports_parallel (with the archive safety gate)
# --------------------------------------------------------------------------


def test_extract_parallel_happy_path_and_shortcut(tmp_path, capsys):
    archive = _make_archive(tmp_path, "sosreport-a-12345.tar.xz", "sosreport-a-12345")

    extracted = extract_sosreports_parallel([str(archive)])
    assert extracted
    assert extracted[0] == str(tmp_path / "sosreport-a-12345")
    assert "[OK] sosreport-a-12345.tar.xz (extracted)" in capsys.readouterr().out

    # Second run: already-extracted shortcut, no re-extraction
    extracted = extract_sosreports_parallel([str(archive)])
    assert extracted == [str(tmp_path / "sosreport-a-12345")]
    assert "(already extracted)" in capsys.readouterr().out


def test_extract_parallel_rejects_path_traversal(tmp_path, capsys):
    """-u trust boundary (regression): archives found by the usage scan
    are validated before extraction, like the -s path."""
    evil = _make_traversal_archive(tmp_path, "sosreport-evil-1.tar.xz")

    extracted = extract_sosreports_parallel([str(evil)])
    assert extracted == []
    out = capsys.readouterr().out
    assert "[FAIL] sosreport-evil-1.tar.xz: Archive rejected" in out
    assert "escapes" in out
    assert not (tmp_path.parent / "escape").exists()


def test_extract_parallel_rejects_non_sosreport_shape(tmp_path, capsys):
    archive = _make_archive(tmp_path, "sosreport-odd-1.tar.xz", "randomstuff")
    extracted = extract_sosreports_parallel([str(archive)])
    assert extracted == []
    assert "does not look like a sosreport" in capsys.readouterr().out


def test_extract_parallel_unknown_format(tmp_path, capsys, monkeypatch):
    """Validation is faked OK so the format branch is reached: an
    extension without a tar variant reports 'Unknown archive format'."""
    monkeypatch.setattr(
        "tool.sap_cluster_checks.access.archive_safety.validate_sosreport_archive",
        lambda p: (True, ""),
    )

    weird = tmp_path / "sosreport-x.rar"
    weird.write_bytes(b"junk")
    extracted = extract_sosreports_parallel([str(weird)])
    assert extracted == []
    assert "Unknown archive format" in capsys.readouterr().out


def test_extract_parallel_tar_error_and_empty(tmp_path, capsys, monkeypatch):
    """A failing tar (through the shared extraction helper) is reported
    per archive; the extracted list stays empty."""
    from types import SimpleNamespace

    import tool.sap_cluster_checks.access.archive_safety as safety

    archive = _make_archive(tmp_path, "sosreport-b-2.tar.xz", "sosreport-b-2")
    monkeypatch.setattr(
        safety.subprocess,
        "run",
        lambda cmd, **kw: SimpleNamespace(returncode=1, stdout="", stderr="corrupt xz stream"),
    )
    extracted = extract_sosreports_parallel([str(archive)])
    assert extracted == []
    assert "corrupt xz stream" in capsys.readouterr().out

    # Empty input list: no-op
    assert extract_sosreports_parallel([]) == []


# --------------------------------------------------------------------------
# check_for_updates (real temporary git repository)
# --------------------------------------------------------------------------


def _git(cwd, *args):
    subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        timeout=10,
    )


def _make_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "file.txt").write_text("v1\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "c1")
    return repo


def test_check_for_updates_quiet_when_up_to_date(tmp_path, capsys):
    repo = _make_repo(tmp_path)
    check_for_updates(Path(repo))
    assert "newer version" not in capsys.readouterr().out


def test_check_for_updates_silent_outside_git_repo(tmp_path, capsys):
    plain = tmp_path / "plain"
    plain.mkdir()
    check_for_updates(Path(plain))
    captured = capsys.readouterr()
    assert "newer version" not in captured.out


def test_check_for_updates_reports_behind(tmp_path, capsys):
    repo = _make_repo(tmp_path)
    # Simulate being behind: the remote-tracking ref points at the tip
    # while HEAD sits one commit earlier, with @{u} configured
    (repo / "file.txt").write_text("v2\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "c2")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(repo, "reset", "-q", "--hard", "HEAD~1")
    _git(repo, "config", "branch.main.remote", ".")
    _git(repo, "config", "branch.main.merge", "refs/remotes/origin/main")

    check_for_updates(Path(repo))
    out = capsys.readouterr().out
    assert "A newer version is available" in out
    assert "1 commit(s) behind" in out
    assert "git pull" in out


# --------------------------------------------------------------------------
# Spinner
# --------------------------------------------------------------------------


def test_spinner_noop_without_tty(capsys):
    """In tests/pipes stdout is not a tty: the context manager must not
    spawn the animation thread, and exit must be instant."""
    import sys

    from tool.sap_cluster_checks.lib.utils import Spinner

    assert sys.stdout.isatty() is False
    with Spinner("Checking nodes") as spinner:
        spinner.update("Still checking")
        assert spinner.message == "Still checking"
    # No spinner frames written to the captured (non-tty) stdout
    assert capsys.readouterr().out == ""


def test_spinner_fallback_frames_on_unicode_error(monkeypatch):
    from tool.sap_cluster_checks.lib.utils import Spinner

    class NoUnicodeStdout:
        encoding = "ascii"

        def isatty(self):
            return True

        def write(self, s):
            if any(ord(c) > 127 for c in s):
                raise UnicodeEncodeError("ascii", s, 0, 1, "no unicode")
            return len(s)

        def flush(self):
            pass

    monkeypatch.setattr(utils_mod.sys, "stdout", NoUnicodeStdout())
    spinner = Spinner("msg")
    assert spinner.frames == Spinner.FALLBACK_FRAMES
