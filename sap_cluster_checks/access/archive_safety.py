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
- members whose path traverses a previously-seen symlink member: on
  disk tar resolves the path through the symlink, so a crafted chain
  ('a/b/l -> ../..', 'a/b/l/s -> ../..', 'a/b/l/s/pwn') would leave
  the extraction root even though every member looks rooted when
  resolved textually (R-1, re-review 2026-12-17). Hardlinks to a
  symlink member are rejected for the same reason.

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
import shutil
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
    if member.islnk():
        # F15 (external audit 2026-12-16): tar resolves HARDLINK targets
        # against the extraction ROOT, not against the member's own
        # directory (that rule is for symlinks only). A member
        # 'sosreport-x/h' with linkname '../evil' escaped validation and
        # created a hardlink aliasing a file outside the extraction dir,
        # breaking the module's stated contract.
        resolved = posixpath.normpath(target)
    else:
        base = posixpath.dirname(member.name.replace("\\", "/"))
        resolved = posixpath.normpath(posixpath.join(base, target))
    return resolved.startswith("..") or resolved == "/" or posixpath.isabs(resolved)


def validate_sosreport_archive(archive_path: str) -> tuple:
    """Validate an untrusted archive before extraction.

    Returns (ok, reason); reason is empty when ok. Never extracts -
    members are listed lazily, so even a crafted archive is only read,
    never written to disk.
    """
    # B5: bounds for the lazy iteration. Extraction has a timeout; the
    # validation loop had none - a crafted many-member archive or an
    # uncompressed-size bomb could hang the run forever (and the
    # discovery fan-out waited indefinitely for it). 100k members and
    # 20 GiB cover every real sosreport seen (largest: ~2 GiB, ~40k
    # members) with an order of magnitude of headroom.
    MAX_MEMBERS = 100_000
    MAX_UNCOMPRESSED = 20 * 1024**3

    try:
        with tarfile.open(archive_path, "r") as tf:  # compression auto-detected
            has_sosreport_dir = False
            has_sos_marker = False
            top_levels = set()
            count = 0
            total_size = 0
            # R-1 (re-review 2026-12-17): normalized paths of SYMLINK
            # members seen so far, in archive order. A member whose path
            # traverses one of them is rejected: the validator resolves
            # member names textually, but on disk tar resolves them
            # through the symlink - a chain ('a/b/l -> ../..',
            # 'a/b/l/s -> ../..', 'a/b/l/s/pwn') was accepted by the
            # validator and only GNU tar's deferred-symlink behaviour
            # kept the file inside the extraction root. No real sosreport
            # nests members below a symlinked directory (sos does not
            # follow symlinked dirs when collecting).
            symlink_paths = set()
            for member in tf:
                count += 1
                if count > MAX_MEMBERS:
                    return (False, f"too many members: >{MAX_MEMBERS}")
                total_size += member.size
                if total_size > MAX_UNCOMPRESSED:
                    return (
                        False,
                        f"uncompressed size exceeds {MAX_UNCOMPRESSED} bytes (at member {count})",
                    )
                name = member.name
                norm = posixpath.normpath(name.replace("\\", "/"))

                if _member_escapes(name):
                    return (False, f"member path escapes the extraction directory: {name!r}")
                if _link_escapes(member):
                    return (
                        False,
                        f"symlink/hardlink target escapes the extraction directory: {name!r} -> {member.linkname!r}",
                    )
                if member.ischr() or member.isblk():
                    return (False, f"device node not allowed in a sosreport: {name!r}")

                traversed = None
                parts = norm.split("/")
                for i in range(1, len(parts)):
                    if "/".join(parts[:i]) in symlink_paths:
                        traversed = "/".join(parts[:i])
                        break
                if traversed is None and member.islnk() and member.linkname:
                    # a hardlink to a symlink member aliases the symlink
                    # itself - same traversal, one hop later
                    if posixpath.normpath(member.linkname.replace("\\", "/")) in symlink_paths:
                        traversed = posixpath.normpath(member.linkname.replace("\\", "/"))
                if traversed is not None:
                    return (
                        False,
                        f"member path traverses a symlink ({traversed!r}): {name!r}",
                    )
                if member.issym():
                    symlink_paths.add(norm)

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


def run_sosreport_extraction(
    archive_path: str, base_dir: str = None, timeout: int = 300, expected_dir: str = None
) -> tuple:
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

    expected_dir (B6): when given, extraction goes into a temporary
    directory first and is moved into place only after tar succeeded -
    an interrupted extraction (timeout, Ctrl-C, full disk) can no
    longer leave a partial directory that later runs treat as a
    complete sosreport. Without expected_dir the caller manages
    locations (their conventions differ).
    """
    ok, reason = validate_sosreport_archive(archive_path)
    if not ok:
        return (False, f"Archive rejected (not accepted as a sosreport): {reason}")

    if base_dir is None:
        base_dir = os.path.dirname(archive_path)

    if expected_dir:
        # Fresh staging dir next to the target: same filesystem, so the
        # final move is a rename, not a copy
        staging = os.path.join(base_dir, f".partial-{os.path.basename(expected_dir)}-{os.getpid()}")
        if os.path.exists(staging):
            shutil.rmtree(staging)
        os.makedirs(staging, mode=0o700)
        ok, reason = _run_tar_extraction(archive_path, staging, timeout)
        if not ok:
            shutil.rmtree(staging, ignore_errors=True)
            return (False, reason)
        try:
            entries = os.listdir(staging)
            staged_name = entries[0] if len(entries) == 1 else None
            expected_name = os.path.basename(expected_dir.rstrip("/"))
            if (
                staged_name
                and os.path.isdir(os.path.join(staging, staged_name))
                # same identity rule the callers used: exact name, or the
                # sosreport- prefix convention. A differently-named top
                # dir must NOT silently become expected_dir (wrong
                # attribution: report which node's data it is).
                and (
                    staged_name == expected_name
                    or (
                        staged_name.startswith("sosreport-")
                        and expected_name.startswith(staged_name[:20])
                    )
                )
            ):
                # usual shape: one sosreport-* directory
                staged = os.path.join(staging, staged_name)
            elif not staged_name or os.path.isfile(os.path.join(staging, staged_name)):
                # flat archive (unpacked sos markers): stage as the dir
                staged = staging
            else:
                found = ", ".join(sorted(entries)[:5]) or "(empty)"
                shutil.rmtree(staging, ignore_errors=True)
                return (
                    False,
                    f"Extraction produced no sosreport directory (expected {expected_name}); "
                    f"archive top-level entries: {found}",
                )
            if os.path.exists(expected_dir):
                # a leftover from an interrupted pre-B6 run: it can only
                # be this archive's own extraction artifact
                shutil.rmtree(expected_dir)
            os.replace(staged, expected_dir)
            if staged != staging:
                os.rmdir(staging)
        except Exception as e:  # noqa: BLE001 - reason kept, staging removed
            shutil.rmtree(staging, ignore_errors=True)
            return (False, f"moving extraction into place failed: {e}")
        return (True, "")

    ok, reason = _run_tar_extraction(archive_path, base_dir, timeout)
    return (ok, reason)


def _run_tar_extraction(archive_path: str, dest_dir: str, timeout: int) -> tuple:
    """tar with privilege-stripping flags into dest_dir (validated only)."""

    # Privilege-stripping flags on every tar variant (defense in depth
    # on top of the pre-extraction validation)
    extract_flags = ["--no-same-owner", "--no-same-permissions"]
    archive_name = os.path.basename(archive_path)
    if archive_path.endswith((".tar.xz", ".txz")):
        cmd = ["tar", "xJf", archive_path, *extract_flags, "-C", dest_dir]
    elif archive_path.endswith((".tar.gz", ".tgz")):
        cmd = ["tar", "xzf", archive_path, *extract_flags, "-C", dest_dir]
    elif archive_path.endswith(".tar.bz2"):
        cmd = ["tar", "xjf", archive_path, *extract_flags, "-C", dest_dir]
    elif archive_path.endswith(".tar"):
        cmd = ["tar", "xf", archive_path, *extract_flags, "-C", dest_dir]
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
    except subprocess.TimeoutExpired as e:
        return (False, f"Extract timed out after {timeout}s: {(e.stderr or '')[-200:]}")
    except Exception as e:  # noqa: BLE001 - reason kept
        return (False, str(e))

    if result.returncode != 0:
        return (False, f"Extract failed: {(result.stderr or '').strip()[-200:]}")
    return (True, "")
