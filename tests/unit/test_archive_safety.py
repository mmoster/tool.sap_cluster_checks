"""Pre-extraction validation of untrusted sosreport archives.

SOSreports are untrusted input; _extract_sosreport used to run
'tar xJf <archive> -C <dir>' with zero member validation. Every
archive is now validated first (access/archive_safety.py): a real
sosreport must pass, attacks must be rejected with the reason.
"""

import tarfile
from io import BytesIO

from tool.sap_cluster_checks.access.archive_safety import validate_sosreport_archive


def _add_file(tf, name, content=b"x"):
    info = tarfile.TarInfo(name)
    info.size = len(content)
    tf.addfile(info, BytesIO(content))


def _add_symlink(tf, name, target):
    info = tarfile.TarInfo(name)
    info.type = tarfile.SYMTYPE
    info.linkname = target
    tf.addfile(info)


def _add_device(tf, name):
    info = tarfile.TarInfo(name)
    info.type = tarfile.CHRTYPE
    tf.addfile(info)


def _make_tar(tmp_path, name, builder):
    path = tmp_path / name
    with tarfile.open(path, "w:gz") as tf:
        builder(tf)
    return str(path)


def test_real_sosreport_shape_passes(tmp_path):
    def build(tf):
        _add_file(tf, "sosreport-dc1hana1-2026-09-14-abc/etc/hostname", b"dc1hana1\n")
        _add_file(tf, "sosreport-dc1hana1-2026-09-14-abc/version.txt", b"sos report: 4.10.0\n")
        _add_file(tf, "sosreport-dc1hana1-2026-09-14-abc/sos_commands/pacemaker/pcs_config", b"x")

    ok, reason = validate_sosreport_archive(_make_tar(tmp_path, "good.tar.gz", build))
    assert ok, reason


def test_flat_archive_with_sos_marker_passes(tmp_path):
    def build(tf):
        _add_file(tf, "version.txt", b"sos report: 4.10.0\n")
        _add_file(tf, "sos_commands/pacemaker/pcs_config", b"x")

    ok, reason = validate_sosreport_archive(_make_tar(tmp_path, "flat.tar.gz", build))
    assert ok, reason


def test_safe_relative_symlink_passes(tmp_path):
    def build(tf):
        _add_file(tf, "sosreport-node1-123/version.txt", b"sos\n")
        _add_symlink(tf, "sosreport-node1-123/sos_commands/link", "../version.txt")

    ok, reason = validate_sosreport_archive(_make_tar(tmp_path, "symlink-ok.tar.gz", build))
    assert ok, reason


def test_path_traversal_is_rejected(tmp_path):
    def build(tf):
        _add_file(tf, "sosreport-node1-123/version.txt", b"sos\n")
        _add_file(tf, "sosreport-node1-123/../../evil.sh", b"#!/bin/sh\n")

    ok, reason = validate_sosreport_archive(_make_tar(tmp_path, "traversal.tar.gz", build))
    assert not ok
    assert "escapes" in reason


def test_absolute_member_path_is_rejected(tmp_path):
    def build(tf):
        _add_file(tf, "sosreport-node1-123/version.txt", b"sos\n")
        _add_file(tf, "/etc/cron.d/evil", b"x")

    ok, reason = validate_sosreport_archive(_make_tar(tmp_path, "absolute.tar.gz", build))
    assert not ok
    assert "escapes" in reason


def test_symlink_escape_is_rejected(tmp_path):
    def build(tf):
        _add_file(tf, "sosreport-node1-123/version.txt", b"sos\n")
        _add_symlink(tf, "sosreport-node1-123/sos_commands/sneaky", "/etc/passwd")

    ok, reason = validate_sosreport_archive(_make_tar(tmp_path, "symlink-escape.tar.gz", build))
    assert not ok
    assert "escapes" in reason and "target" in reason


def test_char_device_is_rejected(tmp_path):
    def build(tf):
        _add_file(tf, "sosreport-node1-123/version.txt", b"sos\n")
        _add_device(tf, "sosreport-node1-123/dev/zero")

    ok, reason = validate_sosreport_archive(_make_tar(tmp_path, "device.tar.gz", build))
    assert not ok
    assert "device node" in reason


def test_fifo_member_is_allowed(tmp_path):
    """Real sosreports contain FIFOs (systemd plugin captures
    run/systemd/sessions/*.ref); extracting one is harmless."""

    def build(tf):
        _add_file(tf, "sosreport-node1-123/version.txt", b"sos\n")
        info = tarfile.TarInfo("sosreport-node1-123/run/systemd/sessions/3.ref")
        info.type = tarfile.FIFOTYPE
        tf.addfile(info)

    ok, reason = validate_sosreport_archive(_make_tar(tmp_path, "fifo.tar.gz", build))
    assert ok, reason


def test_arbitrary_archive_is_rejected(tmp_path):
    """A well-formed tar that is simply not a sosreport must be refused."""

    def build(tf):
        _add_file(tf, "hello.txt", b"not a sosreport")
        _add_file(tf, "data.bin", b"\x00\x01")

    ok, reason = validate_sosreport_archive(_make_tar(tmp_path, "random.tar.gz", build))
    assert not ok
    assert "does not look like a sosreport" in reason


def test_empty_archive_is_rejected(tmp_path):
    ok, reason = validate_sosreport_archive(_make_tar(tmp_path, "empty.tar.gz", lambda tf: None))
    assert not ok
    assert "empty" in reason


def test_non_tar_file_is_rejected(tmp_path):
    path = tmp_path / "fake.tar.gz"
    path.write_bytes(b"this is not a tar archive at all")
    ok, reason = validate_sosreport_archive(str(path))
    assert not ok


def test_missing_file_is_rejected(tmp_path):
    ok, reason = validate_sosreport_archive(str(tmp_path / "nope.tar.gz"))
    assert not ok
