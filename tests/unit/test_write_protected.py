"""Generated files are written with restrictive permissions (SEC-4).

The SSH recording path always used 0600, but reports, run status,
access config, and config snapshots were written with default umask
(0644) while carrying collected cluster output. Every generated file
now goes through write_protected (secure-create + fchmod).
"""

import os
import stat

from sap_cluster_checks.lib.utils import write_protected


def test_new_file_created_0600(tmp_path):
    p = tmp_path / "report.yaml"
    write_protected(str(p), "content: secret-ish")
    mode = stat.S_IMODE(os.stat(p).st_mode)
    assert mode == 0o600
    assert p.read_text() == "content: secret-ish"


def test_bytes_payload(tmp_path):
    p = tmp_path / "report.pdf"
    write_protected(str(p), b"%PDF-1.4 fake")
    assert p.read_bytes() == b"%PDF-1.4 fake"
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600


def test_preexisting_file_is_tightened(tmp_path):
    """Rewrites of existing files (access config) get 0600 too."""
    p = tmp_path / "cluster_access_config.yaml"
    p.write_text("old: content\n")
    os.chmod(p, 0o644)
    write_protected(str(p), "new: content\n")
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
    assert p.read_text() == "new: content\n"


def test_custom_mode(tmp_path):
    p = tmp_path / "shared.yaml"
    write_protected(str(p), "x", mode=0o640)
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o640


def test_write_refuses_to_follow_symlinks(tmp_path):
    """F19 (external audit 2026-12-16): a planted
    results/last_run_status.yaml -> ~/.bashrc symlink was truncated and
    chmod'd 0600. O_NOFOLLOW refuses to write through it (the recording
    path in executor.py has had this posture for a while)."""
    import pytest

    target = tmp_path / "precious.txt"
    target.write_text("original content\n")
    link = tmp_path / "link.yaml"
    link.symlink_to(target)

    with pytest.raises(OSError):
        write_protected(str(link), "attacker data\n")

    assert target.read_text() == "original content\n", "the symlink target must not be touched"
    assert link.is_symlink()
