"""--update: explicitly admin-invoked upgrade for git deployments.

The tool never updates itself automatically: no update happens during
a health check run, and nothing reaches for the network unless the
admin explicitly runs this command. --update IS the manual mechanism:

    sap-hc --update             # fast-forward to the newest release tag
    sap-hc --update main        # newest main-branch state (development)
    sap-hc --update --yes       # scripted, no confirmation prompt

It refuses a dirty working tree, fast-forwards only (never merges
diverged history), reinstalls the package when it is pip-installed
(v3.0.0 dropped the 'tool' import namespace - the console script must
be regenerated), and verifies the new version from outside this
process.
"""

import os
import re
import subprocess
import sys

from ..version import __version__
from .utils import prompt_choice

_TAG_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")


def _repo_root():
    """The deployment root: the parent of the sap_cluster_checks package.

    For git-clone / pip -e deployments this is the repository itself;
    for wheel installations it is site-packages (never a git repo, so
    the caller falls into the manual-guidance path).
    """
    from pathlib import Path

    return Path(__file__).parent.parent.parent.resolve()


def _git(args, cwd, timeout=60):
    return subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, text=True, timeout=timeout, check=False
    )


def _run(cmd, cwd=None, timeout=120):
    return subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _latest_release_tag(repo) -> str:
    out = _git(["tag", "--list", "v*"], repo).stdout or ""
    tags = []
    for line in out.splitlines():
        m = _TAG_RE.match(line.strip())
        if m:
            tags.append((tuple(int(x) for x in m.groups()), line.strip()))
    return max(tags)[1] if tags else None


def _is_ancestor(repo, ancestor, descendant) -> bool:
    return _git(["merge-base", "--is-ancestor", ancestor, descendant], repo).returncode == 0


def _dirty(repo):
    """Modified or staged files block the fast-forward; untracked do not.

    R-10 (re-review 2026-12-17): a FAILED git status printed nothing
    and counted as clean - fail closed now, an unreadable worktree
    blocks the update.
    """
    res = _git(["status", "--porcelain"], repo)
    if res.returncode != 0:
        print(f"error: cannot read the worktree state ({(res.stderr or '').strip()[-200:]})")
        print("  - the update is refused (fail closed)")
        return True  # refuse
    return any(not line.startswith("?? ") for line in (res.stdout or "").splitlines())


def _tag_signature_state(repo, tag) -> str:
    """'signed', 'unsigned' or 'bad' for a tag (R-10, re-review
    2026-12-17). A signed tag that fails git verify-tag is 'bad'; a
    tag without a signature is 'unsigned' (warned, not fatal - all
    tags to date are unsigned; releases should switch to signed tags)."""
    if not tag:
        return "unsigned"
    raw = _git(["cat-file", "tag", tag], repo)
    if raw.returncode != 0:
        return "unsigned"
    if "BEGIN PGP SIGNATURE" not in (raw.stdout or ""):
        return "unsigned"
    verified = _git(["verify-tag", tag], repo, timeout=60)
    return "signed" if verified.returncode == 0 else "bad"


def _confirm(prompt: str, assume_yes: bool) -> bool:
    if assume_yes:
        return True
    answer = prompt_choice(f"{prompt} [y/N]: ", cancel_note="")
    return answer is not None and answer.lower() in ("y", "yes", "j", "ja")


def _reinstall(repo) -> bool:
    """Reinstall the package when the deployment is pip-managed."""
    egg_info = (repo / "sap_cluster_checks.egg-info").exists()
    pip_installed = (
        _run([sys.executable, "-m", "pip", "show", "sap-cluster-checks"]).returncode == 0
    )
    if not (egg_info or pip_installed):
        print("  Source checkout detected - no reinstall needed.")
        return True
    print("  Reinstalling the package (regenerates the console script) ...")
    result = _run(
        [sys.executable, "-m", "pip", "install", "-e", ".", "--quiet"], cwd=repo, timeout=300
    )
    if result.returncode != 0:
        print(f"  warning: pip reinstall failed: {(result.stderr or '').strip()[-200:]}")
        print("  Run manually: python3 -m pip install -e .")
        return False
    return True


def run_update(target: str = "release", assume_yes: bool = False) -> int:
    """Entry point for --update. Returns the process exit code."""
    repo = _repo_root()

    # Nice-to-have (external audit 2026-12-16): the reinstall runs pip
    # build hooks from the fetched tree and converts wheel installs to
    # editable ones - as root that deserves an explicit warning (the
    # project's own S6 posture checks root everywhere else)
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        print("[WARNING] Running --update as root: the reinstall executes pip")
        print("          build hooks from the fetched tree with root privileges.")
        print("          Prefer a non-root user; cluster access never needs root locally.")

    if _git(["rev-parse", "--git-dir"], repo).returncode != 0:
        print("This installation is not a git deployment - nothing to fast-forward.")
        print("\nUpdate manually instead:")
        print("  pipx upgrade sap-cluster-checks        # pipx installs")
        print("  # or reinstall from the latest release wheel (see README)")
        return 1

    if _dirty(repo):
        print("error: the working tree has local modifications - refusing to upgrade.")
        print("  Commit or stash them first:  git stash")
        return 1

    print("Fetching from origin ...")
    fetch = _git(["fetch", "--tags", "--quiet", "origin"], repo, timeout=120)
    if fetch.returncode != 0:
        print(f"error: git fetch failed: {(fetch.stderr or '').strip()}")
        return 1

    if target == "main":
        ref = "origin/main"
        if _git(["rev-parse", "--verify", "--quiet", ref], repo).returncode != 0:
            print(f"error: {ref} not found after fetch.")
            return 1
        target_desc = "main branch state"
    else:
        ref = _latest_release_tag(repo)
        if not ref:
            print("error: no release tags (vX.Y.Z) found in the repository.")
            return 1
        target_desc = f"release {ref}"

    head = _git(["rev-parse", "HEAD"], repo).stdout.strip()
    ref_sha = _git(["rev-parse", ref], repo).stdout.strip()

    if head == ref_sha:
        print(f"Already at the {target_desc}.")
        print("(This was the --update ACTION. Documentation: sap-hc --describe update)")
        return 0
    if _is_ancestor(repo, ref_sha, head):
        print(f"Already beyond the {target_desc} (development state) - nothing to do.")
        print("(This was the --update ACTION. Documentation: sap-hc --describe update)")
        return 0
    if not _is_ancestor(repo, head, ref_sha):
        print("error: local HEAD has diverged from the target - refusing to")
        print("  fast-forward. Resolve manually (git log, git rebase or git reset).")
        return 1

    behind = _git(["rev-list", "--count", f"{head}..{ref_sha}"], repo).stdout.strip()

    # R-10 (re-review 2026-12-17): a tag with a BAD signature is
    # refused before anything is merged or installed. Unsigned tags
    # warn (all tags to date are unsigned; releases should switch to
    # signed tags).
    if target != "main":
        sig_state = _tag_signature_state(repo, ref)
        if sig_state == "bad":
            print(f"error: tag {ref} carries an INVALID signature - refusing to update.")
            return 1
        if sig_state == "unsigned":
            print(f"\n  [NOTE] tag {ref} is unsigned - its origin is not verifiable.")
            print("         (Releases should publish signed tags: git tag -s.)")

    print(f"\n  Current: {__version__}  ({head[:8]})")
    print(f"  Target:  {target_desc}  ({ref_sha[:8]})")
    print(f"  Delta:   {behind} commit(s) behind")

    m = _TAG_RE.match(ref) if target != "main" else None
    if m and int(m.group(1)) > int(str(__version__).split(".")[0]):
        print("\n  [NOTE] Major version jump - check CHANGELOG.md for breaking")
        print("         changes. (v3.0.0 dropped the 'tool' import namespace;")
        print("         pip-installed console scripts are regenerated by the")
        print("         reinstall below.)")

    if not _confirm(f"\nFast-forward to {target_desc}?", assume_yes):
        print("Aborted - nothing changed.")
        return 1

    merge = _git(["merge", "--ff-only", ref], repo, timeout=120)
    if merge.returncode != 0:
        print(f"error: fast-forward failed: {(merge.stderr or '').strip()}")
        print(f"  Resolve manually: git merge --ff-only {ref}")
        return 1

    # F-12 (re-review 2026-12-17): the success check verified that
    # SOME version imports - not that it is the target version. A stale
    # or shadowing installation printed "Upgrade complete" with the old
    # version (B4-type false success). The expected version comes from
    # the tree we just merged to.
    show = _git(["show", f"{ref_sha}:sap_cluster_checks/version.py"], repo)
    expected = None
    if show.returncode == 0:
        m2 = re.search(r'__version__\s*=\s*"([^"]+)"', show.stdout or "")
        if m2:
            expected = m2.group(1)

    # B4: a failed reinstall must not print "Upgrade complete" and
    # return 0 - the console script may still be the old one
    if not _reinstall(repo):
        print("  The fast-forward is complete, but the reinstall failed -")
        print("  finish manually: python3 -m pip install -e .")
        return 1

    # Verify from OUTSIDE this process: the running code is the old
    # version. cwd outside the repo (B4): with cwd=repo the import came
    # from the source tree, so it succeeded even after a failed reinstall
    import tempfile

    verify = _run(
        [
            sys.executable,
            "-c",
            "from sap_cluster_checks.version import __version__; print(__version__)",
        ],
        cwd=tempfile.gettempdir(),
    )
    new_version = (verify.stdout or "").strip()
    if verify.returncode != 0 or not new_version:
        print("warning: could not verify the new version import - check the")
        print("         installation manually (sap-hc --version).")
        return 1
    if expected and new_version != expected:
        print(f"error: upgrade incomplete: the import still reports {new_version},")
        print(f"       expected {expected} - another installation shadows this one.")
        print("       Check 'pip show sap-cluster-checks' and reinstall with")
        print("       'python3 -m pip install -e . --force-reinstall'.")
        return 1
    print(f"\nUpgrade complete: {new_version}  (was {__version__}).")
    return 0
