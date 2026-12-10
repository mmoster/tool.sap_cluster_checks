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

import posixpath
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
