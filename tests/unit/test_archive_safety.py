"""Pre-extraction validation of untrusted sosreport archives.

SOSreports are untrusted input; _extract_sosreport used to run
'tar xJf <archive> -C <dir>' with zero member validation. Every
archive is now validated first (access/archive_safety.py): a real
sosreport must pass, attacks must be rejected with the reason.
"""

import tarfile
from io import BytesIO

from sap_cluster_checks.access.archive_safety import validate_sosreport_archive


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


# --------------------------------------------------------------------------
# run_sosreport_extraction: the single hardened extraction entry
# --------------------------------------------------------------------------


def _make_real_sosreport_archive(tmp_path, name="sosreport-a-1.tar.xz"):
    """A real archive that passes validation: sosreport-* top dir."""
    import shutil

    top_dir = name[: -len(".tar.xz")]
    staging = tmp_path / "staging" / top_dir
    (staging / "sos_commands").mkdir(parents=True)
    (staging / "version.txt").write_text("sos 4.6.0\n")
    archive = tmp_path / name
    with tarfile.open(archive, "w:xz") as tf:
        tf.add(staging, arcname=top_dir)
    shutil.rmtree(tmp_path / "staging")
    return str(archive)


def test_extraction_command_carries_privilege_stripping_flags(tmp_path, monkeypatch):
    """Regression (security review of 0119ef5): every tar invocation
    from the shared extraction entry must pass --no-same-owner and
    --no-same-permissions, whatever the archive format."""
    import sap_cluster_checks.access.archive_safety as safety

    archive = _make_real_sosreport_archive(tmp_path)
    seen_cmds = []

    # S-5: the tar call runs through executor.run_local
    def recorder(cmd, timeout=None):
        seen_cmds.append(cmd)
        return True, ""

    monkeypatch.setattr(safety.executor, "run_local", recorder)

    ok, message = safety.run_sosreport_extraction(archive, str(tmp_path))
    assert ok is True, message

    assert len(seen_cmds) == 1
    cmd = seen_cmds[0]
    assert cmd[0:3] == ["tar", "xJf", archive]
    assert "--no-same-owner" in cmd
    assert "--no-same-permissions" in cmd
    assert cmd[-2:] == ["-C", str(tmp_path)]


def test_extraction_dispatches_tar_variants(tmp_path, monkeypatch):
    """gz and plain tar archives pick the matching tar flavor (all with
    the privilege-stripping flags). Validation is faked OK so files
    need not exist for the dispatch branch."""
    import sap_cluster_checks.access.archive_safety as safety

    seen_cmds = []

    def recorder(cmd, timeout=None):
        seen_cmds.append(cmd)
        return True, ""

    monkeypatch.setattr(safety, "validate_sosreport_archive", lambda p: (True, ""))
    monkeypatch.setattr(safety.executor, "run_local", recorder)

    ok, _ = safety.run_sosreport_extraction(str(tmp_path / "a.tar.gz"), str(tmp_path))
    assert ok is True and seen_cmds[-1][1] == "xzf"

    ok, _ = safety.run_sosreport_extraction(str(tmp_path / "a.tgz"), str(tmp_path))
    assert ok is True and seen_cmds[-1][1] == "xzf"

    ok, _ = safety.run_sosreport_extraction(str(tmp_path / "a.tar.bz2"), str(tmp_path))
    assert ok is True and seen_cmds[-1][1] == "xjf"

    ok, _ = safety.run_sosreport_extraction(str(tmp_path / "a.txz"), str(tmp_path))
    assert ok is True and seen_cmds[-1][1] == "xJf"

    ok, _ = safety.run_sosreport_extraction(str(tmp_path / "a.tar"), str(tmp_path))
    assert ok is True and seen_cmds[-1][1] == "xf"

    n_before = len(seen_cmds)
    ok, message = safety.run_sosreport_extraction(str(tmp_path / "a.rar"), str(tmp_path))
    assert ok is False and "Unknown archive format" in message
    assert len(seen_cmds) == n_before  # the .rar never ran tar


def test_extraction_rejects_before_running_tar(tmp_path, monkeypatch):
    """A traversal archive is rejected without executing tar at all."""
    import sap_cluster_checks.access.archive_safety as safety

    evil = _make_tar(
        tmp_path,
        "sosreport-evil-1.tar.gz",
        lambda tf: _add_file(tf, "../escape"),
    )
    monkeypatch.setattr(safety.executor, "run_local", None)  # would explode if called

    ok, message = safety.run_sosreport_extraction(evil, str(tmp_path))
    assert ok is False
    assert "Archive rejected" in message


def test_extraction_reports_tar_failure_and_timeout(tmp_path, monkeypatch):
    import sap_cluster_checks.access.archive_safety as safety

    archive = _make_real_sosreport_archive(tmp_path)
    monkeypatch.setattr(
        safety.executor,
        "run_local",
        lambda cmd, timeout=None: (False, "xz stream is corrupt"),
    )
    ok, message = safety.run_sosreport_extraction(archive, str(tmp_path))
    assert ok is False and "Extract failed: xz stream is corrupt" in message

    # S-5: the timeout lives inside run_local
    monkeypatch.setattr(
        safety.executor,
        "run_local",
        lambda cmd, timeout=None: (False, f"Command timed out after {timeout}s"),
    )
    ok, message = safety.run_sosreport_extraction(archive, str(tmp_path))
    assert ok is False and "timed out" in message

    # run_local's own boundary catches everything; the fake mirrors
    # its contract: (False, reason), never a raise
    monkeypatch.setattr(
        safety.executor,
        "run_local",
        lambda cmd, timeout=None: (False, "Command failed: no space left"),
    )
    ok, message = safety.run_sosreport_extraction(archive, str(tmp_path))
    assert ok is False and "no space left" in message


def test_member_escapes_empty_name_is_not_an_escape(tmp_path):
    """Negative pin for the last uncovered branch: an empty member name
    means 'no escape' - tar does not produce such entries, the guard
    just must not crash on the comparison."""
    import sap_cluster_checks.access.archive_safety as safety

    assert safety._member_escapes("") is False


def test_extraction_defaults_base_dir_to_archive_directory(tmp_path):
    """Negative pin for the other uncovered branch: callers that omit
    base_dir get the archive's own directory (documented default -
    the two production callers always pass an explicit base_dir, so
    the default needed its own proof that it extracts into
    dirname(archive_path))."""
    import sap_cluster_checks.access.archive_safety as safety

    subdir = tmp_path / "reports"
    subdir.mkdir()
    archive = _make_real_sosreport_archive(subdir)

    ok, message = safety.run_sosreport_extraction(archive)  # no base_dir
    assert ok is True, message
    assert (subdir / "sosreport-a-1" / "version.txt").exists(), (
        "the archive must extract next to itself when base_dir is omitted"
    )


def _add_hardlink(tf, name, target):
    info = tarfile.TarInfo(name)
    info.type = tarfile.LNKTYPE
    info.linkname = target
    tf.addfile(info)


class TestF15HardlinkEscape:
    """F15 (external audit 2026-12-16): tar resolves HARDLINK targets
    against the extraction ROOT, not against the member's directory
    (that rule is for symlinks). A hardlink with linkname '../evil'
    escaped validation while the module's contract promises 'rejects
    anything that writes outside'. No hardlink test existed."""

    def test_escaping_hardlink_is_rejected(self, tmp_path):
        def build(tf):
            _add_file(tf, "sosreport-x/sos_commands/some_cmd")
            _add_hardlink(tf, "sosreport-x/h", "../evil")

        ok, reason = validate_sosreport_archive(_make_tar(tmp_path, "hl-escape.tar.gz", build))
        assert ok is False
        assert "link" in reason.lower() or ".." in reason

    def test_hardlink_rooted_in_archive_is_accepted(self):
        """A legitimate hardlink whose target names an archive member
        (rooted at the extraction root, as tar does) must pass."""
        from pathlib import Path
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "hl-ok.tar.gz"
            with tarfile.open(path, "w:gz") as tf:
                _add_file(tf, "sosreport-x/etc/hosts")
                _add_hardlink(tf, "sosreport-x/hardlink", "sosreport-x/etc/hosts")
            ok, reason = validate_sosreport_archive(str(path))
            assert ok is True, reason

    def test_symlink_rule_unchanged(self, tmp_path):
        """Symlinks keep the dirname-based resolution (a relative target
        inside the member's directory stays fine)."""

        def build(tf):
            _add_file(tf, "sosreport-x/sos_commands/data")
            _add_symlink(tf, "sosreport-x/sos_commands/link", "data")

        ok, reason = validate_sosreport_archive(_make_tar(tmp_path, "sl-ok.tar.gz", build))
        assert ok is True, reason


class TestR1SymlinkChain:
    """R-1 (re-review 2026-12-17): a member path that traverses a
    previously-seen symlink member was accepted by the validator. Every
    member looks rooted when resolved textually, but on disk tar
    resolves the path through the symlink - with 'a/b/l -> ../..',
    'a/b/l/s -> ../..', 'a/b/l/s/pwn' the file escapes the extraction
    root unless GNU tar's deferred-symlink handling happens to block
    it. The validator must reject the chain itself."""

    def test_symlink_chain_traversal_is_rejected(self, tmp_path):
        def build(tf):
            _add_file(tf, "sosreport-x/version.txt", b"sos\n")
            _add_symlink(tf, "sosreport-x/a/b/l", "../../..")
            _add_symlink(tf, "sosreport-x/a/b/l/s", "../../..")
            _add_file(tf, "sosreport-x/a/b/l/s/pwn", b"escaped\n")

        ok, reason = validate_sosreport_archive(_make_tar(tmp_path, "chain.tar.gz", build))
        assert ok is False
        assert "traverses a symlink" in reason

    def test_file_below_a_safe_symlink_is_rejected_too(self, tmp_path):
        """Even an inward-pointing symlink as a DIRECTORY component must
        not carry members: tar resolves them through the link, which is
        not what the textual check sees."""

        def build(tf):
            _add_file(tf, "sosreport-x/version.txt", b"sos\n")
            _add_symlink(tf, "sosreport-x/sos_commands/link", ".")
            _add_file(tf, "sosreport-x/sos_commands/link/data", b"x")

        ok, reason = validate_sosreport_archive(_make_tar(tmp_path, "below.tar.gz", build))
        assert ok is False
        assert "traverses a symlink" in reason

    def test_hardlink_to_a_symlink_member_is_rejected(self, tmp_path):
        """A hardlink whose target is a symlink member aliases the
        symlink itself - same escape, one hop later."""

        def build(tf):
            _add_file(tf, "sosreport-x/version.txt", b"sos\n")
            _add_symlink(tf, "sosreport-x/sos_commands/link", "../..")
            _add_hardlink(tf, "sosreport-x/h", "sosreport-x/sos_commands/link")

        ok, reason = validate_sosreport_archive(_make_tar(tmp_path, "hl-to-sl.tar.gz", build))
        assert ok is False
        assert "traverses a symlink" in reason

    def test_plain_symlink_without_children_still_passes(self, tmp_path):
        """sos archives DO contain symlinks (e.g. sos_commands helpers);
        only members NESTED BELOW one are rejected."""

        def build(tf):
            _add_file(tf, "sosreport-x/version.txt", b"sos\n")
            _add_file(tf, "sosreport-x/sos_commands/pacemaker/pcs_config", b"x")
            _add_symlink(tf, "sosreport-x/sos_commands/current", "../version.txt")

        ok, reason = validate_sosreport_archive(_make_tar(tmp_path, "sl-alone.tar.gz", build))
        assert ok is True, reason
