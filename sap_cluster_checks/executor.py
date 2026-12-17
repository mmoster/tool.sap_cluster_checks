#!/usr/bin/env python3
"""Unified command executor for layer 1 (source_definitions) data collection.

One place to run commands, for the rules engine, the access discovery, and
the main CLI. Replaces the three duplicated executor implementations and
their quote-escaping pattern.

Design:

- Local invocations (ssh, ansible) are built as ARGV LISTS and run without
  a shell. There is no quote escaping anywhere: the remote command string
  is passed to ssh as a single argv element and travels verbatim.
- The remote command itself REMAINS a shell string, by design: layer-1
  rule commands are pipelines (crm_mon | grep ...), and the remote shell
  is their interpreter. The command source is the trusted rule YAML in
  this repository, not user input.
- Host keys: BatchMode=yes plus StrictHostKeyChecking=yes (strict) by
  default - an unknown host key fails the connection, which is the safe
  behavior for unsupervised runs. First contact with an unpinned host can
  be allowed explicitly via set_trust_new_hosts(True) (wired to the CLI's
  --trust-new-hosts flag), which switches to StrictHostKeyChecking=
  accept-new (trust on first use). A CHANGED host key fails under BOTH
  policies - a re-imaged node must be re-pinned manually with
  'ssh-keygen -R <host>' and never accepted silently.
- run_local_shell() is the single documented exception for commands that
  must run through a LOCAL shell (trusted pipeline commands, e.g.
  discovery one-liners or 'pcs -f cib.xml ... | grep'). It must never
  receive untrusted input.

All functions return (success: bool, output: str) - the contract the
previous executors used.
"""

import json
import logging
import os
import re
import subprocess
import threading
from typing import List, Tuple

logger = logging.getLogger(__name__)

# Shared ssh options: non-interactive, strict host-key verification
SSH_BASE_OPTIONS = [
    "-o",
    "BatchMode=yes",
    "-o",
    "StrictHostKeyChecking=yes",
]

# Opt-in variant for first contact with unpinned hosts (trust on first
# use); selected via set_trust_new_hosts(True).
SSH_TRUST_NEW_OPTIONS = [
    "-o",
    "BatchMode=yes",
    "-o",
    "StrictHostKeyChecking=accept-new",
]

# Process-wide policy consulted by run_ssh/run_scp. Set once at startup
# from the CLI (--trust-new-hosts) before any SSH happens; tests set and
# reset it. run-wide configuration, not hidden mutable state.
_TRUST_NEW_HOSTS = False


def set_trust_new_hosts(enabled: bool) -> None:
    """Select the host-key policy for run_ssh/run_scp.

    False (default): StrictHostKeyChecking=yes - unknown hosts fail.
    True: StrictHostKeyChecking=accept-new - first contact is accepted,
    changed keys still fail.
    """
    global _TRUST_NEW_HOSTS
    _TRUST_NEW_HOSTS = bool(enabled)


def is_trust_new_hosts() -> bool:
    """Return the current host-key policy (see set_trust_new_hosts)."""
    return _TRUST_NEW_HOSTS


DEFAULT_TIMEOUT = 15
DEFAULT_CONNECT_TIMEOUT = 10
DEFAULT_SCP_TIMEOUT = 30

# --- Recording mode (dev/testing) ------------------------------------------
#
# set_recording_path(path) or SAP_HC_RECORD=<file> makes every run_ssh /
# run_scp call append one JSON line with the (host, command, output)
# triple. The resulting corpus is replayed in tests (ssh_replay) so the
# discovery and check paths run offline. Recording never changes
# behavior and swallows its own errors.

_recording_lock = threading.Lock()
_recording_path = None  # explicit path; None = fall back to the env var
_recording_warned = False
_recording_failed_warned = False

# Secret-shaped assignments in command output (fence agents carry
# passwd=/password= parameters; pcs stonith config prints them)
_SECRET_KEY_GROUP = (
    r"(?:[a-z_]*_)?(?:passwd|password|secret|token|api_?key|access_?key|community)[a-z_]*"
)
_SECRET_RE = re.compile(
    rf"(?i)\b({_SECRET_KEY_GROUP})"
    r"\s*[=:]\s*(\"[^\"]*\"|'[^']*'|\S+)"
)
# R-2 (re-review 2026-12-17): quoted-key and XML forms the plain
# assignment regex cannot see. JSON members ('"passwd": "x"') fail the
# plain regex because the quote sits between key and colon; XML
# nvpair attributes ('name="passwd" value="x"') hide the value behind
# the unrelated 'value' key.
_SECRET_JSON_MEMBER_RE = re.compile(
    rf"(?i)[\"']({_SECRET_KEY_GROUP})[\"'](\s*:\s*)(\"[^\"]*\"|'[^']*'|\S+)"
)
_SECRET_XML_NVPAIR_RE = re.compile(
    rf"(?i)(name\s*=\s*[\"'])({_SECRET_KEY_GROUP})([\"']\s+value\s*=\s*[\"'])[^\"']*[\"']"
)


def is_secret_key(key: str) -> bool:
    """Does this parameter name carry a secret?

    THE one secret-key vocabulary, shared with _SECRET_RE (review
    round 2, S5): ingestion-side filters used to check for 'pass' only,
    while this module's own redaction knows secret, token, api_key,
    access_key and SNMP community strings - classic fence-agent
    credentials. Ingestion and redaction must agree on what a secret
    is or the narrower side silently stores what the wider one masks.
    """
    if not isinstance(key, str):
        return False
    return bool(re.fullmatch(_SECRET_KEY_GROUP, key.strip(), re.IGNORECASE))


# Hostname plausibility (RFC 1123-ish): alnum/hyphen/dot labels only.
_HOSTNAME_RE = re.compile(
    r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$"
)


def valid_hostname(name) -> bool:
    """Is this a plausible hostname?

    Ingestion-side check (review round 2, S4): node names come from
    REMOTE-CONTROLLED output (corosync.conf, crm_node listings,
    sosreport content) and used to flow unchecked into saved configs
    and reports - _validate_target only rejected them again at
    connection time, far too late for everything that happens in
    between (config storage, report labels, directory names). A real
    hostname is alnum/hyphen/dot; everything else (path separators,
    spaces, shell metachars, leading dashes smuggling ssh options) is
    rejected so it never enters the saved data at all.
    """
    if not isinstance(name, str) or not name or len(name) > 253:
        return False
    return bool(_HOSTNAME_RE.match(name))


def set_recording_path(path) -> None:
    """Enable/disable recording of run_ssh/run_scp calls (dev/testing).

    A non-None path wins over the SAP_HC_RECORD environment variable;
    None clears the explicit path (the env var applies again, if set).
    """
    global _recording_path
    _recording_path = str(path) if path else None


def _active_recording_path():
    if _recording_path is not None:
        return _recording_path
    return os.environ.get("SAP_HC_RECORD") or None


def _redact_secrets(text: str) -> str:
    """Mask credential-looking assignments before anything hits disk."""
    text = _SECRET_RE.sub(lambda m: f"{m.group(1)}=REDACTED", text)
    text = _SECRET_JSON_MEMBER_RE.sub(lambda m: f'"{m.group(1)}"{m.group(2)}"REDACTED"', text)
    text = _SECRET_XML_NVPAIR_RE.sub(
        lambda m: f'{m.group(1)}{m.group(2)}{m.group(3)}REDACTED"', text
    )
    return text


def redact_secrets(text: str) -> str:
    """Public form of the recording redaction: mask credential-looking
    assignments before they reach reports, not only recordings."""
    return _redact_secrets(text)


def redact_secrets_deep(obj):
    """Redact credential-looking strings throughout a nested structure.

    Applies _redact_secrets to every string in dicts, lists, and tuples;
    other types pass through unchanged. A STRING value under a
    secret-shaped key (is_secret_key) is the secret itself and is
    replaced wholesale (R-2, re-review 2026-12-17: {'passwd': 's3cret'}
    used to pass unchanged - the assignment regex only sees
    'passwd=x' text). Non-string values under secret-shaped keys keep
    their type: 'hacluster_password' is a bool in install status, and
    a bool cannot leak a credential. Used at the report seams (YAML
    dump, PDF render) so generated files stay clean by enforcement,
    not by convention.
    """
    if isinstance(obj, str):
        return _redact_secrets(obj)
    if isinstance(obj, dict):
        redacted = {}
        for k, v in obj.items():
            if isinstance(v, str) and is_secret_key(k):
                redacted[k] = "REDACTED"
            else:
                redacted[k] = redact_secrets_deep(v)
        return redacted
    if isinstance(obj, (list, tuple)):
        converted = [redact_secrets_deep(v) for v in obj]
        return tuple(converted) if isinstance(obj, tuple) else converted
    return obj


def _record(record: dict) -> None:
    global _recording_warned, _recording_failed_warned
    path = _active_recording_path()
    if not path:
        return
    try:
        with _recording_lock:
            if not _recording_warned:
                logger.warning("Recording SSH calls to %s (secrets redacted, file mode 0600)", path)
                _recording_warned = True
            record = dict(record)
            for field in ("cmd", "output"):
                if isinstance(record.get(field), str):
                    record[field] = _redact_secrets(record[field])
            # Restrictive create, no symlink following
            fd = os.open(
                path,
                os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0),
                0o600,
            )
            with os.fdopen(fd, "a") as f:
                f.write(json.dumps(record) + "\n")
    except Exception as e:  # noqa: BLE001 - error boundary: recording must never break the call
        # ...but a broken recording must not go unnoticed until the
        # replay (review X1): warn once, the run itself continues. Under
        # the lock too (M3): concurrent writers raced the flag and could
        # emit the warning twice.
        with _recording_lock:
            if not _recording_failed_warned:
                _recording_failed_warned = True
                logger.warning("Recording to %s failed, the recording is incomplete: %s", path, e)


def _validate_target(host: str, user: str) -> None:
    """Reject host/user values that could smuggle ssh options or break argv.

    Hosts and users come from saved config YAML and CLI input; a leading
    dash would make ssh parse them as options (e.g. -oProxyCommand=...),
    and embedded whitespace/control characters corrupt the argv list.
    """
    for label, value in (("host", host), ("user", user)):
        if not value:
            # Empty host is always invalid; empty user is the documented
            # "no user@ prefix" case.
            if label == "host":
                raise ValueError("Invalid host: (empty)")
            continue
        if value != value.strip():
            raise ValueError(f"Invalid {label}: {value!r} (leading/trailing whitespace)")
        if value.startswith("-"):
            raise ValueError(f"Invalid {label}: {value!r} (must not start with '-')")
        if any(ch.isspace() or ord(ch) < 32 for ch in value):
            raise ValueError(f"Invalid {label}: {value!r} (whitespace/control characters)")
        # R-9 (re-review 2026-12-17): the host field accepts ':', '@'
        # and '/' - weaker than valid_hostname, while every ingestion
        # site already applies it. A value like 'host:1234' or
        # 'user@host' silently changes what ssh connects to.
        if label == "host" and not valid_hostname(value):
            raise ValueError(f"Invalid {label}: {value!r} (not a plausible hostname)")


def _validate_path(value: str, label: str = "path") -> None:
    """Reject path arguments that could smuggle options into an argv
    list (M3, five-pillar review: inventory paths come from saved config
    YAML). Relative paths are fine; empty or dash-leading values are
    not."""
    if not value:
        return  # no path given -> the flag is omitted
    if not isinstance(value, str):
        raise ValueError(f"Invalid {label}: {value!r} (must be a string)")
    if value != value.strip():
        raise ValueError(f"Invalid {label}: {value!r} (leading/trailing whitespace)")
    if value.startswith("-"):
        raise ValueError(f"Invalid {label}: {value!r} (must not start with '-')")


def build_ssh_argv(
    host: str,
    remote_cmd: str,
    user: str = "root",
    connect_timeout: int = DEFAULT_CONNECT_TIMEOUT,
    trust_new_hosts: bool = False,
    extra_options: List[str] = None,
) -> List[str]:
    """Build the ssh invocation as an argv list (pure, testable).

    remote_cmd is passed as a single argv element - ssh forwards it to the
    remote shell verbatim, so no quoting/escaping is needed or possible.
    A non-root user gets 'sudo ' prefixed to the remote command (executed
    on the remote side). trust_new_hosts picks the host-key option list;
    the module-wide policy (set_trust_new_hosts) is read by run_ssh, not
    here - this builder stays pure. extra_options are appended after the
    standard options (e.g. ServerAliveInterval for long-running commands).
    """
    _validate_target(host, user)
    if user and user != "root":
        remote_cmd = f"sudo {remote_cmd}"
    options = SSH_TRUST_NEW_OPTIONS if trust_new_hosts else SSH_BASE_OPTIONS
    argv = [
        "ssh",
        *options,
        "-o",
        f"ConnectTimeout={connect_timeout}",
    ]
    if extra_options:
        argv.extend(extra_options)
    argv.append(f"{user}@{host}" if user else host)
    argv.append(remote_cmd)
    return argv


def build_scp_argv(
    host: str,
    remote_path: str,
    local_path: str,
    user: str = "root",
    connect_timeout: int = DEFAULT_CONNECT_TIMEOUT,
    trust_new_hosts: bool = False,
) -> List[str]:
    """Build a remote-to-local scp invocation as an argv list (pure).

    There is no upload use case in this tool; only downloads are built.
    Host-key policy mirrors build_ssh_argv. R-9 (re-review 2026-12-17):
    the paths come from saved config and cluster data - they run
    through _validate_path like the inventory paths (M3).
    """
    _validate_target(host, user)
    _validate_path(remote_path, "remote_path")
    _validate_path(local_path, "local_path")
    options = SSH_TRUST_NEW_OPTIONS if trust_new_hosts else SSH_BASE_OPTIONS
    return [
        "scp",
        *options,
        "-o",
        f"ConnectTimeout={connect_timeout}",
        f"{user}@{host}:{remote_path}" if user else f"{host}:{remote_path}",
        local_path,
    ]


def build_ansible_argv(
    host: str, remote_cmd: str = None, module: str = "shell", inventory: str = None
) -> List[str]:
    """Build the ansible invocation as an argv list (pure, testable).

    The host is validated like SSH targets: it comes from saved config
    and cluster/sosreport data, so injection-shaped values (leading
    dashes, embedded whitespace/semicolons) are rejected before they
    ever reach an argv list. The inventory path is validated the same
    way (M3): it also comes from config, and a leading dash would make
    ansible parse it as an option.
    """
    _validate_target(host, None)
    argv = ["ansible", host]
    if inventory:
        _validate_path(inventory, "inventory")
        argv += ["-i", inventory]
    argv += ["-m", module]
    if remote_cmd is not None:
        argv += ["-a", remote_cmd]
    argv += ["-o"]
    return argv


def run_local(argv: List[str], timeout: int = DEFAULT_TIMEOUT) -> Tuple[bool, str]:
    """Run a local command from an argv list, no shell involved.

    E2 (M3): failures carry stderr through _failed_output - this used
    to drop it, so a failing local probe returned an empty string with
    no reason. Recorded like the remote paths so SAP_HC_RECORD corpora
    are complete.
    """
    if not isinstance(argv, list) or not all(isinstance(a, str) for a in argv):
        raise ValueError(f"Invalid local argv: {argv!r} (must be a list of strings)")
    try:
        result = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            timeout=timeout,
        )
        if result.returncode == 0:
            success, output = True, result.stdout
        else:
            success, output = False, _failed_output(result.stdout, result.stderr)
    except subprocess.TimeoutExpired:
        success, output = False, f"Command timed out after {timeout}s"
    except Exception as exc:  # noqa: BLE001 - error boundary, mirrors old contract
        success, output = False, str(exc)
    _record(
        {
            "kind": "local",
            "cmd": " ".join(argv),
            "success": success,
            "output": output,
        }
    )
    return success, output


def run_ansible_inventory(inventory_path: str = None, timeout: int = 60) -> Tuple[bool, str]:
    """List the ansible inventory as YAML (local, argv list, no shell).

    M3 (five-pillar review): ssh_discovery used to run ansible-inventory
    via a direct subprocess call, bypassing validation, E2 stderr
    diagnostics and the recording.
    """
    argv = ["ansible-inventory", "--list", "--yaml"]
    if inventory_path:
        _validate_path(inventory_path, "inventory")
        argv += ["-i", inventory_path]
    return run_local(argv, timeout=timeout)


def _failed_output(stdout: str, stderr: str) -> str:
    """Output for a FAILED execution: stdout plus the stderr reason.

    E2 (review round 2): ssh/scp/ansible write their diagnostics to
    stderr - 'Permission denied (publickey)', 'Connection timed out',
    scp's 'No such file or directory'. Returning stdout-only turned
    every access error into a generic 'command produced no output
    (service down)'. Success paths NEVER call this - parsed output
    stays pure stdout.
    """
    stdout_text = stdout or ""
    stderr_text = (stderr or "").strip()
    if not stderr_text:
        return stdout_text
    stdout_stripped = stdout_text.strip()
    if stdout_stripped:
        return f"{stdout_stripped}\n{stderr_text}"
    return stderr_text


def run_local_shell(cmd: str, timeout: int = DEFAULT_TIMEOUT) -> Tuple[bool, str]:
    """Run a trusted command through the LOCAL shell.

    Documented exception to the no-shell rule: some layer-1 commands are
    pipelines that must run locally (discovery one-liners, 'pcs -f
    cib.xml ... | grep'). The command must come from trusted sources
    (rule YAML in this repository, hardcoded discovery strings) - never
    from user input.
    """
    try:
        result = subprocess.run(
            cmd,
            shell=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            timeout=timeout,
        )
        if result.returncode == 0:
            return True, result.stdout
        # E2: local pipeline failures carry their stderr (pcs errors)
        return False, _failed_output(result.stdout, result.stderr)
    except subprocess.TimeoutExpired:
        return False, f"Command timed out after {timeout}s"
    except Exception as exc:  # noqa: BLE001 - error boundary, mirrors old contract
        return False, str(exc)


def run_ssh(
    host: str,
    remote_cmd: str,
    user: str = "root",
    timeout: int = DEFAULT_TIMEOUT,
    connect_timeout: int = DEFAULT_CONNECT_TIMEOUT,
    extra_options: List[str] = None,
) -> Tuple[bool, str]:
    """Run a command on a remote host via ssh (no local shell).

    remote_cmd is a remote-shell string (pipelines allowed); see the
    module docstring for why that is safe. The host-key policy is the
    module-wide setting (set_trust_new_hosts).
    """
    argv = build_ssh_argv(
        host,
        remote_cmd,
        user,
        connect_timeout,
        trust_new_hosts=_TRUST_NEW_HOSTS,
        extra_options=extra_options,
    )
    try:
        result = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            timeout=timeout,
        )
        if result.returncode == 0:
            success, output = True, result.stdout
        else:
            success = False
            if result.returncode == 255:
                # E2: exit 255 means ssh ITSELF failed (auth, network,
                # key problems) and the reason is on stderr. Other
                # non-zero codes mean the REMOTE command failed - those
                # keep pure stdout so 'unreachable' stays distinguishable
                # from 'command not installed' (E1 heuristic).
                output = _failed_output(result.stdout, result.stderr)
            else:
                output = result.stdout
    except subprocess.TimeoutExpired:
        success, output = False, f"Command timed out after {timeout}s"
    except Exception as exc:  # noqa: BLE001 - error boundary, mirrors old contract
        success, output = False, str(exc)
    _record(
        {
            "kind": "ssh",
            "host": host,
            "cmd": remote_cmd,
            "user": user,
            "success": success,
            "output": output,
        }
    )
    return success, output


def run_scp(
    host: str,
    remote_path: str,
    local_path: str,
    user: str = "root",
    timeout: int = DEFAULT_SCP_TIMEOUT,
    connect_timeout: int = DEFAULT_CONNECT_TIMEOUT,
) -> Tuple[bool, str]:
    """Download a file from a remote host via scp (no local shell).

    Remote-to-local only. The host-key policy is the module-wide setting
    (set_trust_new_hosts), mirroring run_ssh.
    """
    argv = build_scp_argv(
        host,
        remote_path,
        local_path,
        user,
        connect_timeout,
        trust_new_hosts=_TRUST_NEW_HOSTS,
    )
    try:
        result = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            timeout=timeout,
        )
        if result.returncode == 0:
            success, output = True, result.stdout
        else:
            # E2: scp prints its reasons ('No such file or directory')
            # on stderr - failures carry them
            success, output = False, _failed_output(result.stdout, result.stderr)
    except subprocess.TimeoutExpired:
        success, output = False, f"Command timed out after {timeout}s"
    except Exception as exc:  # noqa: BLE001 - error boundary, mirrors old contract
        success, output = False, str(exc)
    _record(
        {
            "kind": "scp",
            "host": host,
            "remote_path": remote_path,
            "user": user,
            "success": success,
            "output": output,
        }
    )
    return success, output


def run_ansible(
    host: str,
    remote_cmd: str = None,
    timeout: int = DEFAULT_TIMEOUT,
    module: str = "shell",
    inventory: str = None,
) -> Tuple[bool, str]:
    """Run a command on a remote host via ansible (no local shell).

    M3 (five-pillar review): module= supports -m ping (the access
    probe), inventory= attaches the configured inventory, and every
    ansible call is recorded like run_ssh/run_scp - the SAP_HC_RECORD
    corpus used to miss ansible entirely (the replay harness patched
    only run_ssh).
    """
    argv = build_ansible_argv(host, remote_cmd, module=module, inventory=inventory)
    try:
        result = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            timeout=timeout,
        )
        output = result.stdout
        # Strip the ansible shell-module banner before the '>>' marker
        # (same cleanup the rules engine applied)
        if output and "|" in output and ">>" in output:
            output = output.split(">>", 1)[-1].strip()
        if result.returncode == 0:
            success, output = True, output
        else:
            # E2: ansible failures ('UNREACHABLE!') diagnose on stderr
            success, output = False, _failed_output(output, result.stderr)
    except subprocess.TimeoutExpired:
        success, output = False, f"Command timed out after {timeout}s"
    except Exception as exc:  # noqa: BLE001 - error boundary, mirrors old contract
        success, output = False, str(exc)
    _record(
        {
            "kind": "ansible",
            "host": host,
            "cmd": remote_cmd or f"-m {module}",
            "module": module,
            "inventory": inventory,
            "success": success,
            "output": output,
        }
    )
    return success, output
