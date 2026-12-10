"""Generated files are written with restrictive permissions (SEC-4).

The SSH recording path always used 0600, but reports, run status,
access config, and config snapshots were written with default umask
(0644) while carrying collected cluster output. Every generated file
now goes through write_protected (secure-create + fchmod).
"""

import os
import stat

from tool.sap_cluster_checks.lib.utils import write_protected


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
