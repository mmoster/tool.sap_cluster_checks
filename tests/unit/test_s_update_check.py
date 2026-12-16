"""S6 (Review Round 2): update check runs as root and the docs claim a
prompt/restart flow that does not exist.

The git fetch on every TTY start happens with root privileges in the
typical invocation - a network call root never explicitly asked for.
The fetch is skipped when running as root; the interactive docs now
describe the real passive notice + manual 'git pull' instead of a
20s auto-declining prompt and an auto-restart that are not in the code.
"""

import subprocess

import pytest


@pytest.fixture
def git_repo(tmp_path):
    """A real minimal git repo (rev-parse works; fetch fails gracefully)."""
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=tmp_path, check=True)
    (tmp_path / "readme").write_text("x")
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=tmp_path, check=True)
    return tmp_path


class TestRootSkip:
    def test_no_network_fetch_as_root(self, git_repo, monkeypatch):
        # negative: root must not make un-asked network calls
        from sap_cluster_checks.lib import utils as utils_mod

        argv_seen = []

        def fake_run(argv, **kwargs):
            argv_seen.append(list(argv))
            if argv[:2] == ["git", "rev-parse"]:
                return subprocess.CompletedProcess(argv, 0, ".git\n", "")
            return subprocess.CompletedProcess(argv, 0, "", "")

        monkeypatch.setattr(utils_mod.os, "geteuid", lambda: 0)
        monkeypatch.setattr(utils_mod.subprocess, "run", fake_run)

        utils_mod.check_for_updates(script_dir=git_repo)

        fetched = [a for a in argv_seen if "fetch" in a]
        assert not fetched, "running as root must not git-fetch the network"

    def test_regular_user_still_fetches(self, git_repo, monkeypatch):
        from sap_cluster_checks.lib import utils as utils_mod

        argv_seen = []

        def fake_run(argv, **kwargs):
            argv_seen.append(list(argv))
            if argv[:2] == ["git", "rev-parse"]:
                return subprocess.CompletedProcess(argv, 0, ".git\n", "")
            return subprocess.CompletedProcess(argv, 0, "", "")

        monkeypatch.setattr(utils_mod.os, "geteuid", lambda: 1000)
        monkeypatch.setattr(utils_mod.subprocess, "run", fake_run)

        utils_mod.check_for_updates(script_dir=git_repo)

        assert any("fetch" in a for a in argv_seen), (
            "non-root interactive runs keep the update check"
        )


class TestDocDrift:
    def test_no_false_prompt_or_restart_claims(self):
        # negative: the guide claimed a 20s auto-declining update prompt
        # and an auto-restart - neither exists in the code
        import inspect

        from sap_cluster_checks.lib import installation

        source = inspect.getsource(installation)
        assert "Auto-restart: If updated, restarts" not in source, (
            "there is no update restart: the code prints a notice and "
            "the user runs the upgrade themselves"
        )
        assert "Prompt auto-skips after 20 seconds" not in source
        # M5 (five-pillar review): the guide used to say 'git pull' while
        # the real notice says 'sap-hc --update'
        assert "sap-hc --update" in source
        assert "run 'git pull'" not in source
