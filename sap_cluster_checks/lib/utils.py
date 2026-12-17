"""
Utility functions for SAP Pacemaker Cluster Health Check.

This module contains helper functions for:
- Resource scanning
- SOSreport extraction
- Software update checking
"""

import itertools
import logging
import os
import re
import subprocess
import sys
import threading
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

logger = logging.getLogger(__name__)


def prompt_choice(prompt: str, cancel_note: str = "\n  Cancelled."):
    """THE interactive prompt read (M1.8, five-pillar review): the
    menus kept sixteen hand-synced try/except input() copies with four
    different cancellation UXs. Returns the stripped answer, or None
    when the user cancelled (EOF/Ctrl-C), after printing the cancel
    note. Callers map None to their sentinel.

    The one deliberate exception is menu.show_interactive_menu's
    select()-based read: it must also swallow ValueError/OSError from
    non-tty stdin (pytest, pipelines) and keeps its own handler."""
    try:
        return input(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        print(cancel_note)
        return None


# ---------------------------------------------------------------------------
# E4 (review round 2): temp files must not leak
# ---------------------------------------------------------------------------

_TEMP_FILES_TO_DELETE = []


def register_temp_file_for_cleanup(path) -> None:
    """Register a temp file for deletion at process exit (E4).

    Temp hosts files carry the customer's cluster hostnames into /tmp;
    they were written with NamedTemporaryFile(delete=False) and never
    removed. Note this covers normal exits (atexit) - the execv restart
    paths additionally call cleanup_temp_files() explicitly because
    execv bypasses atexit handlers.
    """
    import atexit

    _TEMP_FILES_TO_DELETE.append(str(path))
    atexit.register(cleanup_temp_files)


def cleanup_temp_files() -> None:
    """Delete all registered temp files. Never raises (E4).

    Called by atexit and explicitly before every os.execv restart.
    """
    while _TEMP_FILES_TO_DELETE:
        path = _TEMP_FILES_TO_DELETE.pop()
        try:
            os.unlink(path)
        except OSError as e:
            # S-9: named, not swallowed; cleanup of the rest continues
            logger.debug("temp file cleanup: %s failed: %s", path, e)


def write_temp_hosts_file(hosts) -> str:
    """Write a temp hosts file and register it for cleanup (E4).

    THE single writer for the interactive/command-line hosts flows - a
    single registration point so no call site can forget cleanup.
    """
    import tempfile

    with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as tmp:
        for host in hosts:
            tmp.write(f"{host}\n")
    register_temp_file_for_cleanup(tmp.name)
    return tmp.name


def restart_process_without_flags(flags=("-D", "--delete-reports")) -> None:
    """Re-exec this program with the given flags removed (E8).

    THE one restart helper (both the cli -D path and the menu's delete
    option go through it):
    - cleans the registered temp files first - os.execv bypasses
      atexit handlers, so an E4 cleanup registered there would never
      run (E4)
    - restarts correctly under 'python -m sap_cluster_checks': naively
      exec'ing the __main__.py FILE breaks relative imports (E8); when
      argv[0] is the module's __main__.py, re-enter via -m
    """
    cleanup_temp_files()
    new_argv = [arg for arg in sys.argv if arg not in flags]
    if new_argv and str(new_argv[0]).endswith(("__main__.py", "__main__.pyc")):
        new_argv = ["-m", "sap_cluster_checks"] + new_argv[1:]
    os.execv(sys.executable, [sys.executable] + new_argv)


# Get script directory for git operations
SCRIPT_DIR = Path(__file__).parent.parent.resolve()


def write_protected(path, data, mode: int = 0o600):
    """Write str/bytes to a file with restrictive permissions.

    Reports, config snapshots, and the access config can carry
    collected cluster output (and the SSH recording path already
    enforces 0600); this gives every generated file the same posture.
    Secure-create (no truncate-before-chmod race): the mode applies at
    creation via os.open and is forced with os.fchmod so pre-existing
    files are tightened too.
    """
    # F19 (external audit 2026-12-16): O_NOFOLLOW refuses to write
    # through a planted symlink (results/last_run_status.yaml ->
    # ~/.bashrc would be truncated and chmod'd 0600) - the recording
    # path in executor.py has had this for a while. getattr for
    # portability; the OSError propagates loudly (E1) instead of
    # silently clobbering the target.
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | nofollow, mode)
    try:
        os.fchmod(fd, mode)
        if isinstance(data, str):
            data = data.encode("utf-8")
        with os.fdopen(fd, "wb", closefd=True) as f:
            f.write(data)
            fd = -1  # fdopen owns and closed it
    finally:
        if fd >= 0:
            os.close(fd)


# P4 (review round 2): scan_for_resources ran ~12 separate '**' glob
# walks (each descending INTO extracted sosreport trees - hundreds of
# files per report, classified as nothing, again and again). One walk,
# pruned subtrees.
_SCAN_ARCHIVE_SUFFIXES = (".tar.xz", ".tar.gz", ".tar.bz2", ".tgz", ".txz")
# C34 alignment: the writer names analysis YAMLs {YYYYMMDD_HHMMSS}_{cluster}.yaml
_SCAN_ANALYSIS_YAML_RE = re.compile(r"^\d{8}_\d{6}_.+\.yaml$")
_SCAN_SKIP_DIRS = {"venv", ".git", "__pycache__", "node_modules", ".cache"}


def scan_for_resources(base_dir: str = ".") -> dict:
    """
    Scan current directory and subdirectories for sosreports, inventory files, and former results.
    Returns dict with found resources.

    P4 (review round 2): a single os.walk classifies everything in one
    pass instead of ~12 '**' globs over the whole tree (the results/
    workspace can hold 160 MB of archives and PDFs). Extracted
    sosreport subtrees ('sosreport-*' dirs) and junk trees (venv, .git,
    __pycache__, node_modules, .cache) are pruned from DESCENT: they
    never classify anything. Note: an archive nested inside an
    extracted sosreport is that report's own packaging, not a user
    resource - it is not listed.
    """
    base_path = Path(base_dir).resolve()
    results = {
        "sosreports_compressed": [],  # .tar.xz, .tar.gz files
        "sosreports_extracted": [],  # sosreport-* directories
        "inventory_files": [],  # ansible inventory files (hosts, inventory.*)
        "hosts_files": [],  # hosts.txt, *_hosts.txt
        "former_results": [],  # analysis + legacy report files
        "config_files": [],  # cluster_access_config.yaml
        "pdf_reports": [],  # *.pdf reports
    }

    if not base_path.is_dir():
        return results

    for root, dirs, files in os.walk(base_path):
        # Prune descent into junk trees and extracted sosreports. The
        # sosreport dir itself is recorded if it is a real extraction.
        for d in list(dirs):
            full = Path(root) / d
            if d in _SCAN_SKIP_DIRS:
                dirs.remove(d)
                continue
            if d.startswith("sosreport-"):
                if (full / "etc").is_dir():
                    results["sosreports_extracted"].append(str(full))
                dirs.remove(d)

        root_path = Path(root)
        parent_dir = root_path.name
        for f in files:
            full = root_path / f
            if f.startswith("sosreport-") and f.endswith(_SCAN_ARCHIVE_SUFFIXES):
                results["sosreports_compressed"].append(str(full))
            elif f in (
                "inventory",
                "inventory.ini",
                "inventory.yaml",
                "inventory.yml",
                "hosts.ini",
            ) or (f == "hosts" and parent_dir == "ansible"):
                results["inventory_files"].append(str(full))
            elif f == "hosts.txt" or f.endswith("_hosts.txt"):
                results["hosts_files"].append(str(full))
            elif f == "cluster_access_config.yaml":
                results["config_files"].append(str(full))
            elif f == "last_run_status.yaml":
                results["former_results"].append(str(full))
            elif f.startswith("health_check_report_") and f.endswith(".yaml"):
                # legacy report-YAML naming, kept for old workspaces
                results["former_results"].append(str(full))
            elif _SCAN_ANALYSIS_YAML_RE.match(f) and not f.endswith("_config.yaml"):
                # the writer's analysis naming (C34 alignment)
                results["former_results"].append(str(full))
            elif f.endswith(".pdf") and (
                f.startswith("health_check_report_") or "_health_check_report_" in f
            ):
                # covers legacy 'health_check_report_*.pdf' and the
                # writer's '{date}_health_check_report_{cluster}_{time}_hc_{id}.pdf'
                results["pdf_reports"].append(str(full))

    # Remove duplicates and sort (one file can match one class only,
    # but the classification is order-stable regardless)
    for key in results:
        results[key] = sorted(list(set(results[key])))

    return results


def extract_sosreports_parallel(archives: list, max_workers: int = 4) -> list:
    """
    Extract multiple sosreport archives in parallel.
    Returns list of extracted directories.
    """
    extracted = []

    def extract_one(archive_path: str) -> tuple:
        """Extract single archive. Returns (success, path_or_error)."""
        archive_name = os.path.basename(archive_path)
        base_dir = os.path.dirname(archive_path)

        # Determine expected directory name (.tar included - M1.7: this
        # list had drifted from the archive_safety one)
        dir_name = archive_name
        for ext in [".tar.xz", ".tar.gz", ".tar.bz2", ".tgz", ".txz", ".tar"]:
            if dir_name.endswith(ext):
                dir_name = dir_name[: -len(ext)]
                break

        expected_dir = os.path.join(base_dir, dir_name)

        # Check if already extracted
        if os.path.isdir(expected_dir):
            return (True, expected_dir, "already extracted")

        # Untrusted input: validation AND extraction go through the
        # single hardened entry in archive_safety (validate first, tar
        # with --no-same-owner --no-same-permissions). Lazy import:
        # access modules import lib, so a module-level import would
        # create a cycle.
        from ..access.archive_safety import run_sosreport_extraction

        # B6: atomic - a partial tree can no longer sit at expected_dir
        ok, message = run_sosreport_extraction(archive_path, base_dir, expected_dir=expected_dir)
        if not ok:
            return (False, archive_path, message)
        return (True, expected_dir, "extracted")

    if not archives:
        return extracted

    print(f"\n  Extracting {len(archives)} sosreport archive(s) in parallel...")

    with ThreadPoolExecutor(max_workers=min(len(archives), max_workers)) as executor:
        futures = {executor.submit(extract_one, arch): arch for arch in archives}
        for future in as_completed(futures):
            archive = futures[future]
            archive_name = os.path.basename(archive)
            try:
                success, path, status = future.result()
                if success:
                    print(f"    [OK] {archive_name} ({status})")
                    extracted.append(path)
                else:
                    print(f"    [FAIL] {archive_name}: {status}")
            except Exception as e:
                print(f"    [ERROR] {archive_name}: {e}")

    return extracted


def check_for_updates(script_dir: Path = None):
    """Check if a newer version is available via git and offer to update.

    S-5 (re-review 2026-12-17): documented exception to the executor
    rule - these git probes run with cwd=script_dir (the installed
    package), inspect the INSTALLATION, not check data, and must never
    land in a replay corpus. update.py's own _git is the same class.
    """
    if script_dir is None:
        script_dir = SCRIPT_DIR

    try:
        # Check if we're in a git repository
        result = subprocess.run(
            ["git", "rev-parse", "--git-dir"],
            cwd=script_dir,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if result.returncode != 0:
            return  # Not a git repo

        # S6 (review round 2): the fetch is a network call that root
        # never explicitly asked for (the typical invocation runs under
        # sudo). Skip the whole remote comparison when privileged - a
        # stale local ref would report misleading numbers.
        if getattr(os, "geteuid", lambda: -1)() == 0:
            return

        # Fetch latest from remote (quietly)
        subprocess.run(
            ["git", "fetch", "--quiet"],
            cwd=script_dir,
            capture_output=True,
            timeout=30,
            check=False,
        )

        # Get local and remote HEAD
        local_head = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=script_dir,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        ).stdout.strip()

        remote_head = subprocess.run(
            ["git", "rev-parse", "@{u}"],
            cwd=script_dir,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        ).stdout.strip()

        if local_head != remote_head:
            # Check how many commits behind
            behind_count = subprocess.run(
                ["git", "rev-list", "--count", f"{local_head}..{remote_head}"],
                cwd=script_dir,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            ).stdout.strip()

            # Only show update notice if actually behind (not if ahead with local commits)
            try:
                behind_int = int(behind_count)
            except ValueError:
                behind_int = 0

            if behind_int > 0:
                print(f"\n[INFO] A newer version is available ({behind_count} commit(s) behind).")
                print("  To update, run: sap-hc --update")
    except Exception as e:  # noqa: BLE001 - boundary is logged
        # Update check is low-stakes; a failure must still leave a
        # diagnostic trace instead of a bare silent pass (E1)
        logger.debug("Update check failed (ignored): %s", e)


class Spinner:
    """
    A simple spinner context manager that shows progress during long operations.
    Usage:
        with Spinner("Checking nodes"):
            do_long_operation()
    """

    FRAMES = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]
    FALLBACK_FRAMES = ["|", "/", "-", "\\"]  # For terminals without Unicode

    def __init__(self, message: str = "Working", delay: float = 0.1):
        self.message = message
        self.delay = delay
        self._stop_event = threading.Event()
        self._thread = None
        # Test if Unicode works - only on a terminal. On redirected
        # stdout (pipes, files) the animation never runs, and probing
        # would pollute the captured output with control characters.
        if not sys.stdout.isatty():
            self.frames = self.FRAMES
            return
        try:
            sys.stdout.write("\r⠋")
            sys.stdout.write("\r \r")
            sys.stdout.flush()
            self.frames = self.FRAMES
        except (UnicodeEncodeError, UnicodeError):
            self.frames = self.FALLBACK_FRAMES

    def _spin(self):
        """Spinner animation loop."""
        spinner = itertools.cycle(self.frames)
        while not self._stop_event.is_set():
            frame = next(spinner)
            sys.stdout.write(f"\r  {frame} {self.message}...")
            sys.stdout.flush()
            self._stop_event.wait(self.delay)
        # Clear the spinner line
        sys.stdout.write("\r" + " " * (len(self.message) + 10) + "\r")
        sys.stdout.flush()

    def __enter__(self):
        # Only show spinner if stdout is a terminal (not redirected)
        if sys.stdout.isatty():
            self._thread = threading.Thread(target=self._spin, daemon=True)
            self._thread.start()
        return self

    def __exit__(self, *args):
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=0.5)

    def update(self, message: str):
        """Update the spinner message."""
        self.message = message
