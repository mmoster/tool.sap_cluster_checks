"""--update against REAL git repositories (coverage round 6).

test_update.py stubs git entirely; these tests build a local 'origin'
with release tags and a clone as the deployment, so the fetch, tag
selection, ancestry checks, and the fast-forward run through real git.
Only pip and the out-of-process version check are stubbed - they would
touch the developer's Python environment.
"""

import subprocess
import sys
from types import SimpleNamespace

import pytest

from sap_cluster_checks.lib import update as update_mod

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]


def _git(cwd, *args):
    return subprocess.run(
        [*GIT, *args], cwd=str(cwd), capture_output=True, text=True, check=True
    ).stdout


def _commit(repo, name, content):
    (repo / name).write_text(content)
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", f"add {name}")


@pytest.fixture
def deployment(tmp_path, monkeypatch):
    """origin: v1.0.0 -> v1.1.0 on 'main'; the clone sits at v1.0.0."""
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "main")
    _commit(origin, "a.txt", "one\n")
    _git(origin, "tag", "v1.0.0")
    _commit(origin, "b.txt", "two\n")
    _git(origin, "tag", "v1.1.0")

    clone = tmp_path / "deploy"
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True, capture_output=True)
    _git(clone, "reset", "-q", "--hard", "v1.0.0")

    calls = []

    def fake_run(cmd, cwd=None, timeout=120):
        calls.append(cmd)
        if "show" in cmd:  # pip show: not pip-installed -> source checkout
            return SimpleNamespace(returncode=1, stdout="", stderr="")
        return SimpleNamespace(returncode=0, stdout="1.1.0\n", stderr="")

    monkeypatch.setattr(update_mod, "_repo_root", lambda: clone)
    monkeypatch.setattr(update_mod, "_run", fake_run)
    monkeypatch.setattr(update_mod, "__version__", "1.0.0")
    return SimpleNamespace(origin=origin, clone=clone, calls=calls)


def test_fast_forward_to_the_newest_release(deployment, capsys):
    assert update_mod.run_update("release", assume_yes=True) == 0
    out = capsys.readouterr().out
    assert "Target:  release v1.1.0" in out
    assert "Delta:   1 commit(s) behind" in out
    assert "Upgrade complete: 1.1.0" in out
    assert (deployment.clone / "b.txt").exists(), "the release content arrived"


def test_untracked_file_in_the_way_fails_the_fast_forward_cleanly(deployment, capsys):
    """Untracked files do not block the dirty check - but one that the
    release would overwrite makes git refuse the fast-forward. The
    update must report it, not pretend success."""
    (deployment.clone / "b.txt").write_text("local scratch\n")
    assert update_mod.run_update("release", assume_yes=True) == 1
    out = capsys.readouterr().out
    assert "fast-forward failed" in out
    assert "git merge --ff-only v1.1.0" in out
    assert (deployment.clone / "b.txt").read_text() == "local scratch\n", "nothing overwritten"


def test_unreachable_origin_fails_the_fetch(deployment, capsys):
    _git(deployment.clone, "remote", "set-url", "origin", str(deployment.origin) + "-gone")
    assert update_mod.run_update("release", assume_yes=True) == 1
    assert "git fetch failed" in capsys.readouterr().out


def test_no_release_tags(tmp_path, monkeypatch, capsys):
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "main")
    _commit(origin, "a.txt", "one\n")
    clone = tmp_path / "deploy"
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True)
    monkeypatch.setattr(update_mod, "_repo_root", lambda: clone)
    assert update_mod.run_update("release", assume_yes=True) == 1
    assert "no release tags" in capsys.readouterr().out


def test_main_target_without_origin_main(tmp_path, monkeypatch, capsys):
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "trunk")
    _commit(origin, "a.txt", "one\n")
    clone = tmp_path / "deploy"
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True)
    monkeypatch.setattr(update_mod, "_repo_root", lambda: clone)
    assert update_mod.run_update("main", assume_yes=True) == 1
    assert "origin/main not found after fetch" in capsys.readouterr().out


def test_failed_version_verification(deployment, monkeypatch, capsys):
    monkeypatch.setattr(
        update_mod,
        "_run",
        lambda cmd, cwd=None, timeout=120: SimpleNamespace(
            returncode=1, stdout="", stderr="ImportError"
        ),
    )
    assert update_mod.run_update("release", assume_yes=True) == 1
    assert "could not verify the new version" in capsys.readouterr().out


def test_failed_pip_reinstall_is_reported(deployment, monkeypatch, capsys):
    (deployment.clone / "sap_cluster_checks.egg-info").mkdir()

    def run(cmd, cwd=None, timeout=120):
        if "install" in cmd:
            return SimpleNamespace(returncode=1, stdout="", stderr="no network")
        return SimpleNamespace(returncode=0, stdout="1.1.0\n", stderr="")

    monkeypatch.setattr(update_mod, "_run", run)
    # B4: a failed reinstall must not exit 0 next to "Upgrade complete"
    assert update_mod.run_update("release", assume_yes=True) == 1
    out = capsys.readouterr().out
    assert "pip reinstall failed: no network" in out
    assert "python3 -m pip install -e ." in out
    assert "Upgrade complete" not in out


def test_confirmation_prompt_on_eof_aborts(deployment, monkeypatch, capsys):
    def eof(prompt):
        raise EOFError

    monkeypatch.setattr("builtins.input", eof)
    assert update_mod.run_update("release", assume_yes=False) == 1
    assert "Aborted - nothing changed" in capsys.readouterr().out
    assert not (deployment.clone / "b.txt").exists()


def test_real_helpers():
    """_repo_root is the parent of the package; _git/_run return
    completed processes without raising on failure."""
    root = update_mod._repo_root()
    assert (root / "sap_cluster_checks" / "version.py").exists()
    assert update_mod._git(["--version"], root).returncode == 0
    assert update_mod._run([sys.executable, "-c", "import sys; sys.exit(3)"]).returncode == 3
