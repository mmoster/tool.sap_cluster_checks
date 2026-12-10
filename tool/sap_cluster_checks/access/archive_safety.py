"""Pre-extraction validation of untrusted sosreport archives.

SOSreport archives are untrusted input: they arrive from third-party
systems and are extracted with tar before analysis. This module lists
the archive content WITHOUT extracting anything and rejects anything
that is not a plausible sosreport or that tries to write outside the
extraction directory:

- absolute member paths and paths containing '..' (tar-slip / path
  traversal)
- character and block device nodes (sosreports never contain them)
- symlinks with absolute targets or targets escaping the extraction
  root

FIFO members are allowed: real sosreports contain them (the systemd
plugin captures `run/systemd/sessions/*.ref` as FIFOs) and extracting
a FIFO creates only an empty named pipe - no content, nothing reads
or writes it during analysis.
- archives that do not look like a sosreport at all (no sosreport-*
  top-level directory and none of the known sos markers)

The validation is deliberately conservative: a rejected archive is
skipped with an error message ('alarm'), never silently extracted.
"""

from __future__ import annotations

import os
import posixpath
import subprocess
import tarfile

# Files/directories every sos report contains (sos_commands is created
# by the sos report run itself; version.txt contains the sos version)
SOSREPORT_MARKERS = ("sos_commands", "sos_reports", "sos_logs", "version.txt")


def _member_escapes(name: str) -> bool:
    """True if a member path cannot be safely rooted in the extraction dir."""
    if not name:
        return False
    if name.startswith("/") or name.startswith("\\"):
        return True
    parts = name.replace("\\", "/").split("/")
    return ".." in parts


def _link_escapes(member: tarfile.TarInfo) -> bool:
    """True if a symlink/hardlink points outside the extraction root."""
    target = member.linkname
    if not target:
        return False
    if target.startswith("/"):
        return True
    base = posixpath.dirname(member.name.replace("\\", "/"))
    resolved = posixpath.normpath(posixpath.join(base, target))
    return resolved.startswith("..") or resolved == "/" or posixpath.isabs(resolved)


def validate_sosreport_archive(archive_path: str) -> tuple:
    """Validate an untrusted archive before extraction.

    Returns (ok, reason); reason is empty when ok. Never extracts -
    members are listed lazily, so even a crafted archive is only read,
    never written to disk.
    """
    try:
        with tarfile.open(archive_path, "r") as tf:  # compression auto-detected
            has_sosreport_dir = False
            has_sos_marker = False
            top_levels = set()
            count = 0
            for member in tf:
                count += 1
                name = member.name

                if _member_escapes(name):
                    return (False, f"member path escapes the extraction directory: {name!r}")
                if _link_escapes(member):
                    return (
                        False,
                        f"symlink/hardlink target escapes the extraction directory: {name!r} -> {member.linkname!r}",
                    )
                if member.ischr() or member.isblk():
                    return (False, f"device node not allowed in a sosreport: {name!r}")

                components = name.replace("\\", "/").split("/")
                first = components[0]
                top_levels.add(first)
                if first.startswith("sosreport-"):
                    has_sosreport_dir = True
                # sos markers appear as the first component in flat
                # archives and as the second below a top-level directory
                head = components[:2]
                if any(m in head for m in SOSREPORT_MARKERS):
                    has_sos_marker = True

            if count == 0:
                return (False, "archive is empty")

            # Shape: everything under a sosreport-* directory, or the
            # known sos markers are present (sos archives unpacked flat)
            if not (has_sosreport_dir or has_sos_marker):
                return (
                    False,
                    "does not look like a sosreport (no sosreport-* directory, "
                    f"none of {', '.join(SOSREPORT_MARKERS)}); top-level entries: "
                    f"{', '.join(sorted(top_levels)[:5])}",
                )
            return (True, "")
    except tarfile.TarError as e:
        return (False, f"not a readable tar archive: {e}")
    except OSError as e:
        return (False, f"cannot open archive: {e}")


def run_sosreport_extraction(archive_path: str, base_dir: str = None, timeout: int = 300) -> tuple:
    """Validate and extract a sosreport archive with privilege-stripping flags.

    THE single extraction entry for sosreport archives in this tool.
    Both callers - sosreport_discovery._extract_sosreport (the -s
    analysis path) and lib/utils.extract_sosreports_parallel (the
    interactive usage scan, -u) - go through here so that validation
    and tar hardening cannot drift apart between branches again (the
    -u path once missed the validation gate entirely, and later the
    flags; see the CHANGELOG Fixed entries and 0119ef5).

    validate_sosreport_archive runs first (path traversal, device
    nodes, symlink escapes, sosreport shape); then tar extracts with
    --no-same-owner --no-same-permissions: running as root, plain tar
    would restore archived uid/gid and permission bits - setuid
    included - from diagnostic data that must never carry privilege.
    The flags also make an additional setuid-mode member check in the
    validator unnecessary for these paths: the bits are never applied.

    Returns (True, "") on success, (False, reason_message) otherwise.
    Directory-location handling stays with the callers (their
    expected-dir conventions differ).
    """
    ok, reason = validate_sosreport_archive(archive_path)
    if not ok:
        return (False, f"Archive rejected (not accepted as a sosreport): {reason}")

    if base_dir is None:
        base_dir = os.path.dirname(archive_path)

    # Privilege-stripping flags on every tar variant (defense in depth
    # on top of the pre-extraction validation)
    extract_flags = ["--no-same-owner", "--no-same-permissions"]
    archive_name = os.path.basename(archive_path)
    if archive_path.endswith((".tar.xz", ".txz")):
        cmd = ["tar", "xJf", archive_path, *extract_flags, "-C", base_dir]
    elif archive_path.endswith((".tar.gz", ".tgz")):
        cmd = ["tar", "xzf", archive_path, *extract_flags, "-C", base_dir]
    elif archive_path.endswith(".tar.bz2"):
        cmd = ["tar", "xjf", archive_path, *extract_flags, "-C", base_dir]
    elif archive_path.endswith(".tar"):
        cmd = ["tar", "xf", archive_path, *extract_flags, "-C", base_dir]
    else:
        return (False, f"Unknown archive format: {archive_name}")

    try:
        result = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return (False, "Extract timed out (>5 min)")
    except Exception as e:
        return (False, str(e))

    if result.returncode != 0:
        return (False, f"Extract failed: {result.stderr[:100]}")
    return (True, "")
