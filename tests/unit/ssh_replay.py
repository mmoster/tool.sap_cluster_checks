"""SSH replay: run discovery and checks offline against a recorded corpus.

Usage in tests:

    corpus = load_corpus(REPO_ROOT / "tests/fixtures/ssh_replay/hana2_cluster.jsonl")
    monkeypatch.setattr("sap_cluster_checks.executor.run_ssh", make_replayer(corpus))

Every (host, cmd) pair must exist in the corpus - an unknown pair raises
AssertionError so corpus drift fails loudly instead of silently passing
(or worse, reaching for a live cluster).
"""

import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def load_corpus(path) -> dict:
    """Load a recording corpus into a {(host, cmd): (success, output)} map."""
    corpus = {}
    with open(path) as f:
        for line in f:
            record = json.loads(line)
            if record.get("kind") != "ssh":
                continue
            corpus[(record["host"], record["cmd"])] = (
                record["success"],
                record["output"],
            )
    return corpus


def make_replayer(corpus: dict):
    """Build a drop-in replacement for executor.run_ssh.

    Matches on (host, cmd); the user and timeouts are ignored (they do
    not change the recorded output). Unknown pairs raise AssertionError
    naming the command and the re-record procedure.
    """
    seen = set()

    def replay_run_ssh(
        host,
        remote_cmd,
        user="root",
        timeout=None,
        connect_timeout=None,
        extra_options=None,
    ):
        key = (host, remote_cmd)
        if key not in corpus:
            raise AssertionError(
                f"SSH replay: no recorded output for ({host!r}, {remote_cmd!r}). "
                f"The corpus is out of date - re-record it with "
                f"SAP_HC_RECORD=<corpus> against the live cluster "
                f"(see tests/unit/ssh_replay.py)."
            )
        seen.add(key)
        return corpus[key]

    replay_run_ssh.seen = seen
    return replay_run_ssh
