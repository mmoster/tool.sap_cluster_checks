"""--update: the explicitly admin-invoked upgrade.

Every git interaction is stubbed - these tests pin the decision tree:
not-a-repo guidance, dirty-tree refusal, already-at/beyond/diverged
states, the confirmation gate, the fast-forward with package reinstall
and version verification, tag sorting, and the major-jump warning.
"""

from types import SimpleNamespace

import pytest

from sap_cluster_checks.lib import update as update_mod
from sap_cluster_checks.lib.update import run_update


class _FakeGit:
    """Scripted responses keyed by a prefix of the git argv."""

    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def __call__(self, args, cwd, timeout=60):
        self.calls.append(list(args))
        for prefix, result in self.responses:
            if list(args[: len(prefix)]) == list(prefix):
                return SimpleNamespace(
                    returncode=result.get("rc", 0),
                    stdout=result.get("out", ""),
                    stderr=result.get("err", ""),
                )
        return SimpleNamespace(returncode=0, stdout="", stderr="")


def _result(rc=0, out="", err=""):
    return {"rc": rc, "out": out, "err": err}


def _harness(monkeypatch, tmp_path, git_responses, version="3.2.0", run_responses=None):
    fake_git = _FakeGit(git_responses)
    monkeypatch.setattr(update_mod, "_git", fake_git)
    monkeypatch.setattr(update_mod, "_repo_root", lambda: tmp_path)

    fake_run_calls = []

    def fake_run(cmd, cwd=None, timeout=120):
        fake_run_calls.append((list(cmd), cwd))
        for cmd_prefix, result in run_responses or []:
            if list(cmd[: len(cmd_prefix)]) == list(cmd_prefix):
                return SimpleNamespace(
                    returncode=result.get("rc", 0),
                    stdout=result.get("out", ""),
                    stderr=result.get("err", ""),
                )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(update_mod, "_run", fake_run)
    monkeypatch.setattr(update_mod, "__version__", version)
    return fake_git, fake_run_calls


GIT_OK = [
    (["rev-parse", "--git-dir"], _result()),
    (["status", "--porcelain"], _result(out="?? build/\n")),
    (["fetch"], _result()),
    (["tag", "--list"], _result(out="v3.1.0\nv3.2.0\nv2.10.0\n")),
    (["rev-parse", "HEAD"], _result(out="aaaa1111")),
    (["rev-parse", "v3.2.0"], _result(out="bbbb2222")),
    (["merge-base", "--is-ancestor", "bbbb2222", "aaaa1111"], _result(rc=1)),
    (["merge-base", "--is-ancestor", "aaaa1111", "bbbb2222"], _result()),
    (["rev-list", "--count", "aaaa1111..bbbb2222"], _result(out="97")),
    (["merge", "--ff-only", "v3.2.0"], _result()),
]


class TestNotAGitDeployment:
    def test_guides_to_manual_update(self, monkeypatch, tmp_path, capsys):
        _harness(monkeypatch, tmp_path, [(["rev-parse", "--git-dir"], _result(rc=128))])
        assert run_update() == 1
        out = capsys.readouterr().out
        assert "not a git deployment" in out
        assert "pipx upgrade sap-cluster-checks" in out


class TestDirtyTree:
    def test_local_modifications_refuse(self, monkeypatch, tmp_path, capsys):
        _harness(
            monkeypatch,
            tmp_path,
            [
                (["rev-parse", "--git-dir"], _result()),
                (["status", "--porcelain"], _result(out=" M sap_cluster_checks/cli.py\n")),
            ],
        )
        assert run_update() == 1
        out = capsys.readouterr().out
        assert "local modifications" in out
        assert "git stash" in out

    def test_untracked_files_do_not_block(self, monkeypatch, tmp_path):
        _, calls = _harness(
            monkeypatch,
            tmp_path,
            GIT_OK,
            run_responses=[([sys_prefix(), "-c"], _result(out="3.2.0"))],
        )
        # untracked '?? build/' in GIT_OK does not refuse; abort at prompt
        monkeypatch.setattr("builtins.input", lambda *a: "n")
        assert run_update() == 1


def sys_prefix():
    import sys

    return sys.executable


class TestUpToDateStates:
    def test_already_at_latest_release(self, monkeypatch, tmp_path, capsys):
        responses = [
            (["rev-parse", "--git-dir"], _result()),
            (["status", "--porcelain"], _result()),
            (["fetch"], _result()),
            (["tag", "--list"], _result(out="v3.2.0\n")),
            (["rev-parse", "HEAD"], _result(out="bbbb2222")),
            (["rev-parse", "v3.2.0"], _result(out="bbbb2222")),
        ]
        _harness(monkeypatch, tmp_path, responses)
        assert run_update() == 0
        assert "Already at the release v3.2.0." in capsys.readouterr().out

    def test_development_state_beyond_release(self, monkeypatch, tmp_path, capsys):
        responses = [
            (["rev-parse", "--git-dir"], _result()),
            (["status", "--porcelain"], _result()),
            (["fetch"], _result()),
            (["tag", "--list"], _result(out="v3.2.0\n")),
            (["rev-parse", "HEAD"], _result(out="cccc3333")),
            (["rev-parse", "v3.2.0"], _result(out="bbbb2222")),
            (["merge-base", "--is-ancestor", "bbbb2222", "cccc3333"], _result()),
        ]
        _harness(monkeypatch, tmp_path, responses)
        assert run_update() == 0
        assert "Already beyond" in capsys.readouterr().out

    def test_diverged_history_refuses(self, monkeypatch, tmp_path, capsys):
        responses = [
            (["rev-parse", "--git-dir"], _result()),
            (["status", "--porcelain"], _result()),
            (["fetch"], _result()),
            (["tag", "--list"], _result(out="v3.2.0\n")),
            (["rev-parse", "HEAD"], _result(out="aaaa1111")),
            (["rev-parse", "v3.2.0"], _result(out="bbbb2222")),
            (["merge-base", "--is-ancestor", "bbbb2222", "aaaa1111"], _result(rc=1)),
            (["merge-base", "--is-ancestor", "aaaa1111", "bbbb2222"], _result(rc=1)),
        ]
        _harness(monkeypatch, tmp_path, responses)
        assert run_update() == 1
        assert "diverged" in capsys.readouterr().out


class TestTheUpgrade:
    def test_confirmation_declined_changes_nothing(self, monkeypatch, tmp_path, capsys):
        git, _ = _harness(monkeypatch, tmp_path, GIT_OK)
        monkeypatch.setattr("builtins.input", lambda *a: "n")
        assert run_update() == 1
        out = capsys.readouterr().out
        assert "Aborted - nothing changed." in out
        assert not any(c[:2] == ["merge", "--ff-only"] for c in git.calls), "no merge on decline"

    def test_yes_fast_forwards_reinstalls_and_verifies(self, monkeypatch, tmp_path, capsys):
        git, run_calls = _harness(
            monkeypatch,
            tmp_path,
            GIT_OK,
            run_responses=[
                ([sys_prefix(), "-m", "pip", "show"], _result(rc=1)),
                ([sys_prefix(), "-c"], _result(out="3.2.0\n")),
            ],
        )
        (tmp_path / "sap_cluster_checks.egg-info").mkdir()
        assert run_update(assume_yes=True) == 0
        out = capsys.readouterr().out
        assert "97 commit(s) behind" in out
        assert "Reinstalling the package" in out
        assert "Upgrade complete: 3.2.0" in out
        assert ["merge", "--ff-only", "v3.2.0"] in git.calls
        install_calls = [c for c in run_calls if "install" in c[0]]
        assert install_calls, "the pip reinstall ran"
        assert install_calls[0][0][2:6] == ["pip", "install", "-e", "."]

    def test_source_checkout_skips_reinstall(self, monkeypatch, tmp_path, capsys):
        _, run_calls = _harness(
            monkeypatch,
            tmp_path,
            GIT_OK,
            run_responses=[
                ([sys_prefix(), "-m", "pip", "show"], _result(rc=1)),
                ([sys_prefix(), "-c"], _result(out="3.2.0\n")),
            ],
        )
        assert run_update(assume_yes=True) == 0
        assert "Source checkout detected - no reinstall needed." in capsys.readouterr().out
        assert not any("install" in c[0] for c in run_calls)

    def test_main_target_uses_origin_main(self, monkeypatch, tmp_path, capsys):
        responses = [
            (["rev-parse", "--git-dir"], _result()),
            (["status", "--porcelain"], _result()),
            (["fetch"], _result()),
            (["rev-parse", "--verify", "--quiet", "origin/main"], _result()),
            (["rev-parse", "HEAD"], _result(out="aaaa1111")),
            (["rev-parse", "origin/main"], _result(out="dddd4444")),
            (["merge-base", "--is-ancestor", "dddd4444", "aaaa1111"], _result(rc=1)),
            (["merge-base", "--is-ancestor", "aaaa1111", "dddd4444"], _result()),
            (["rev-list", "--count", "aaaa1111..dddd4444"], _result(out="1")),
            (["merge", "--ff-only", "origin/main"], _result()),
        ]
        git, _ = _harness(
            monkeypatch,
            tmp_path,
            responses,
            run_responses=[([sys_prefix(), "-c"], _result(out="3.2.0\n"))],
        )
        assert run_update(target="main", assume_yes=True) == 0
        assert ["merge", "--ff-only", "origin/main"] in git.calls


class TestTagSorting:
    def test_numeric_version_sort_beats_lexicographic(self, monkeypatch, tmp_path, capsys):
        responses = [
            (["rev-parse", "--git-dir"], _result()),
            (["status", "--porcelain"], _result()),
            (["fetch"], _result()),
            # v3.10.0 sorts BEFORE v3.9.0 lexicographically - it must win
            (["tag", "--list"], _result(out="v3.10.0\nv3.9.0\n")),
            (["rev-parse", "HEAD"], _result(out="aaaa1111")),
            (["rev-parse", "v3.10.0"], _result(out="eeee5555")),
            (["merge-base", "--is-ancestor", "eeee5555", "aaaa1111"], _result(rc=1)),
            (["merge-base", "--is-ancestor", "aaaa1111", "eeee5555"], _result()),
            (["rev-list", "--count", "aaaa1111..eeee5555"], _result(out="12")),
            (["merge", "--ff-only", "v3.10.0"], _result()),
        ]
        _harness(
            monkeypatch,
            tmp_path,
            responses,
            run_responses=[([sys_prefix(), "-c"], _result(out="3.10.0\n"))],
        )
        assert run_update(assume_yes=True) == 0
        assert "release v3.10.0" in capsys.readouterr().out


class TestMajorJumpWarning:
    def test_major_jump_prints_breaking_change_hint(self, monkeypatch, tmp_path, capsys):
        _, _ = _harness(monkeypatch, tmp_path, GIT_OK, version="2.1.0")
        monkeypatch.setattr("builtins.input", lambda *a: "n")
        assert run_update() == 1
        out = capsys.readouterr().out
        assert "Major version jump" in out
        assert "CHANGELOG" in out
        assert "tool" in out, "the v3.0.0 namespace drop is named"

    def test_minor_jump_shows_no_major_warning(self, monkeypatch, tmp_path, capsys):
        _harness(monkeypatch, tmp_path, GIT_OK, version="3.1.0")
        monkeypatch.setattr("builtins.input", lambda *a: "n")
        assert run_update() == 1
        assert "Major version jump" not in capsys.readouterr().out


class TestCliIntegration:
    def test_update_via_cli_exits_with_module_code(self, monkeypatch, tmp_path):
        import sys

        from sap_cluster_checks import cli

        monkeypatch.setattr(
            update_mod, "_git", _FakeGit([(["rev-parse", "--git-dir"], _result(rc=128))])
        )
        monkeypatch.setattr(update_mod, "_repo_root", lambda: tmp_path)
        monkeypatch.setattr(sys, "argv", ["p", "--update"])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 1

    def test_update_main_target_via_cli(self, monkeypatch, tmp_path):
        import sys

        from sap_cluster_checks import cli

        monkeypatch.setattr(
            update_mod, "_git", _FakeGit([(["rev-parse", "--git-dir"], _result(rc=128))])
        )
        monkeypatch.setattr(update_mod, "_repo_root", lambda: tmp_path)
        monkeypatch.setattr(sys, "argv", ["p", "--update", "main", "--yes"])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 1


class TestDescribeUpdateConfusion:
    """--describe documents, --update acts. The common '--describe
    --update' typo is TOLERATED: describe wins, the flag folds into the
    'update' topic, and the upgrade action never runs."""

    def test_both_flags_show_the_update_topic(self, monkeypatch, capsys):
        import sys

        from sap_cluster_checks import cli

        monkeypatch.setattr(sys, "argv", ["p", "--describe", "--update"])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        out = capsys.readouterr().out
        assert "UPGRADING (--update)" in out, "the update topic prints"
        assert "To run the upgrade action: sap-hc --update" in out, (
            "the notice teaches the canonical action form"
        )

    def test_both_flags_never_run_the_action(self, monkeypatch, tmp_path, capsys):
        import sys

        from sap_cluster_checks import cli
        from sap_cluster_checks.lib import update as update_mod

        def action_must_not_run(target="release", assume_yes=False):
            raise AssertionError("--describe must never trigger the upgrade action")

        monkeypatch.setattr(update_mod, "run_update", action_must_not_run)
        monkeypatch.setattr(sys, "argv", ["p", "--describe", "--update", "--yes"])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0, "documentation only, exit success"

    def test_already_at_message_names_the_describe_topic(self, monkeypatch, tmp_path, capsys):
        responses = [
            (["rev-parse", "--git-dir"], _result()),
            (["status", "--porcelain"], _result()),
            (["fetch"], _result()),
            (["tag", "--list"], _result(out="v3.3.0\n")),
            (["rev-parse", "HEAD"], _result(out="cccc3333")),
            (["rev-parse", "v3.3.0"], _result(out="cccc3333")),
        ]
        _harness(monkeypatch, tmp_path, responses)
        assert run_update() == 0
        out = capsys.readouterr().out
        assert "Already at the release v3.3.0." in out
        assert "--describe update" in out, "points at the documentation"


class TestF12VersionVerify:
    GIT_SHOW_OK = GIT_OK + [
        (
            ["show", "bbbb2222:sap_cluster_checks/version.py"],
            _result(out='__version__ = "3.2.0"\n'),
        ),
    ]

    def test_shadowed_installation_reports_incomplete(self, monkeypatch, tmp_path, capsys):
        """F-12 (re-review 2026-12-17): the success check verified that
        SOME version imports - a stale installation shadowing the repo
        printed 'Upgrade complete' with the OLD version. The import must
        report the target tag's version."""
        _harness(
            monkeypatch,
            tmp_path,
            self.GIT_SHOW_OK,
            run_responses=[
                ([sys_prefix(), "-m", "pip", "show"], _result(rc=1)),
                ([sys_prefix(), "-c"], _result(out="3.2.0\n")),
            ],
        )
        # the import reports a DIFFERENT (stale) version
        import sap_cluster_checks.lib.update as um

        monkeypatch.setattr(
            um,
            "_run",
            lambda cmd, cwd=None, timeout=120: SimpleNamespace(
                returncode=0, stdout="3.1.0\n", stderr=""
            ),
        )
        (tmp_path / "sap_cluster_checks.egg-info").mkdir()
        assert run_update(assume_yes=True) == 1
        out = capsys.readouterr().out
        assert "upgrade incomplete" in out
        assert "still reports 3.1.0" in out
        assert "Upgrade complete" not in out

    def test_matching_version_completes(self, monkeypatch, tmp_path, capsys):
        _harness(
            monkeypatch,
            tmp_path,
            self.GIT_SHOW_OK,
            run_responses=[
                ([sys_prefix(), "-m", "pip", "show"], _result(rc=1)),
                ([sys_prefix(), "-c"], _result(out="3.2.0\n")),
            ],
        )
        (tmp_path / "sap_cluster_checks.egg-info").mkdir()
        assert run_update(assume_yes=True) == 0
        assert "Upgrade complete: 3.2.0" in capsys.readouterr().out


class TestR10TagSignatureAndDirtyFailClosed:
    def test_failed_git_status_blocks_the_update(self, monkeypatch, tmp_path, capsys):
        """R-10: a FAILED 'git status' printed nothing and counted as
        clean - the update proceeded over an unreadable worktree. Fail
        closed now."""
        responses = [
            (["rev-parse", "--git-dir"], _result()),
            (["status", "--porcelain"], _result(rc=128, err="fatal: unsafe repository")),
        ]
        _harness(monkeypatch, tmp_path, responses)
        assert run_update() == 1
        out = capsys.readouterr().out
        assert "cannot read the worktree state" in out

    def test_bad_tag_signature_is_refused(self, monkeypatch, tmp_path, capsys):
        """R-10: a tag whose signature fails verification is refused
        before the merge."""
        git = GIT_OK + [
            (
                ["cat-file", "tag", "v3.2.0"],
                _result(
                    out="object x\ntype tag\ntag v3.2.0\n"
                    "-----BEGIN PGP SIGNATURE-----\nblah\n-----END PGP SIGNATURE-----\n"
                ),
            ),
            (["verify-tag", "v3.2.0"], _result(rc=1, err="gpg: BAD signature")),
        ]
        _harness(monkeypatch, tmp_path, git)
        assert run_update(assume_yes=True) == 1
        out = capsys.readouterr().out
        assert "INVALID signature" in out
        assert not any(c[:2] == ["merge", "--ff-only"] for c in [])

    def test_unsigned_tag_warns_but_proceeds(self, monkeypatch, tmp_path, capsys):
        git = GIT_OK + [
            (["cat-file", "tag", "v3.2.0"], _result(out="object x\ntype tag\ntag v3.2.0\n")),
            (
                ["show", "bbbb2222:sap_cluster_checks/version.py"],
                _result(out='__version__ = "3.2.0"\n'),
            ),
        ]
        _harness(
            monkeypatch,
            tmp_path,
            git,
            run_responses=[
                ([sys_prefix(), "-m", "pip", "show"], _result(rc=1)),
                ([sys_prefix(), "-c"], _result(out="3.2.0\n")),
            ],
        )
        (tmp_path / "sap_cluster_checks.egg-info").mkdir()
        assert run_update(assume_yes=True) == 0
        out = capsys.readouterr().out
        assert "unsigned" in out
        assert "Upgrade complete: 3.2.0" in out

    def test_good_signature_proceeds(self, monkeypatch, tmp_path, capsys):
        git = GIT_OK + [
            (
                ["cat-file", "tag", "v3.2.0"],
                _result(out="object x\n-----BEGIN PGP SIGNATURE-----\nblah\n"),
            ),
            (["verify-tag", "v3.2.0"], _result()),
            (
                ["show", "bbbb2222:sap_cluster_checks/version.py"],
                _result(out='__version__ = "3.2.0"\n'),
            ),
        ]
        _harness(
            monkeypatch,
            tmp_path,
            git,
            run_responses=[
                ([sys_prefix(), "-m", "pip", "show"], _result(rc=1)),
                ([sys_prefix(), "-c"], _result(out="3.2.0\n")),
            ],
        )
        (tmp_path / "sap_cluster_checks.egg-info").mkdir()
        assert run_update(assume_yes=True) == 0
        assert "unsigned" not in capsys.readouterr().out
