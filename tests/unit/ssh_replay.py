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


def load_ansible_corpus(path) -> dict:
    """Load the ansible records of a corpus (M3: run_ansible is
    recorded too): {(host, cmd): (success, output)}. The cmd for a
    module call without a command is "-m <module>"."""
    corpus = {}
    with open(path) as f:
        for line in f:
            record = json.loads(line)
            if record.get("kind") != "ansible":
                continue
            corpus[(record["host"], record["cmd"])] = (
                record["success"],
                record["output"],
            )
    return corpus


def load_local_corpus(path) -> dict:
    """Load the local records of a corpus: {cmd: (success, output)}."""
    corpus = {}
    with open(path) as f:
        for line in f:
            record = json.loads(line)
            if record.get("kind") != "local":
                continue
            corpus[record["cmd"]] = (record["success"], record["output"])
    return corpus


def make_ansible_replayer(corpus: dict, any_host_fallback: bool = False):
    """Drop-in replacement for executor.run_ansible, matching on
    (host, cmd); unknown pairs fail loudly like the ssh replayer."""
    by_cmd = {}
    if any_host_fallback:
        for (h, c), value in corpus.items():
            by_cmd.setdefault(c, value)

    def replay_run_ansible(host, remote_cmd=None, timeout=None, module="shell", inventory=None):
        cmd = remote_cmd if remote_cmd is not None else f"-m {module}"
        key = (host, cmd)
        if key not in corpus:
            if any_host_fallback and cmd in by_cmd:
                return by_cmd[cmd]
            raise AssertionError(
                f"Ansible replay: no recorded output for ({host!r}, {cmd!r}). "
                f"Re-record the corpus with SAP_HC_RECORD=<corpus>."
            )
        return corpus[key]

    return replay_run_ansible


def make_local_replayer(corpus: dict):
    """Drop-in replacement for executor.run_local, matching on the
    joined argv string."""

    def replay_run_local(argv, timeout=None):
        cmd = " ".join(argv)
        if cmd not in corpus:
            raise AssertionError(
                f"Local replay: no recorded output for {cmd!r}. "
                f"Re-record the corpus with SAP_HC_RECORD=<corpus>."
            )
        return corpus[cmd]

    return replay_run_local


def make_replayer(corpus: dict, any_host_fallback: bool = False):
    """Build a drop-in replacement for executor.run_ssh.

    Matches on (host, cmd); the user and timeouts are ignored (they do
    not change the recorded output). Unknown pairs raise AssertionError
    naming the command and the re-record procedure.

    With any_host_fallback=True, a missing (host, cmd) pair falls back
    to the same command recorded from a different host. Cluster-wide
    commands (pcs, crm_node, constraint queries) return the same output
    from every node, but which node executes them is not deterministic:
    multithreaded discovery completes nodes in scheduling order, so a
    re-run can pick a different node for cluster-scope checks than the
    recording run did. The fallback keeps the corpus usable across
    those orders; a command missing from EVERY host still fails loudly.
    """
    seen = set()
    by_cmd = {}
    if any_host_fallback:
        for (h, c), value in corpus.items():
            by_cmd.setdefault(c, value)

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
            if any_host_fallback and remote_cmd in by_cmd:
                seen.add(key)
                return by_cmd[remote_cmd]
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
