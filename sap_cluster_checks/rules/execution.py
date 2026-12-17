"""Per-node execution of a single rule.

ExecutionMixin: preflight availability probing (cached per run, P1),
command execution with the pcs/-f cib.xml transform, output parsing,
expectation evaluation, and the per-node run
(_run_check_on_node_impl): sosreport mode, live collection with
archive fallback, and result construction. The provenance annotation
(_run_check_on_node) marks results whose data came from the
live-to-archive fallback.

The live command REMAINS a remote shell string by design (rule YAML
pipelines); see executor.py for the local argv-list security model.
"""

import logging
import os
import re
from typing import Any, Dict, Tuple

from .. import executor
from .handlers import resolve_handler
from .models import CheckResult, CheckStatus, RuleDefinition, Severity
from .operators import evaluate_expectation

logger = logging.getLogger(__name__)


class ExecutionMixin:
    """Runs one rule on one node: collect, parse, evaluate, result."""

    def _check_cluster_status(
        self, node: str, method: str = "ssh", user: str = None
    ) -> Tuple[bool, bool]:
        """
        Check if cluster is running and if cib.xml exists on a node.
        Returns (cluster_running, cib_available) tuple.
        Caches results per node.
        """
        if node in self._cluster_running:
            return self._cluster_running[node], self._cib_available.get(node, False)

        # Check if pacemaker is running
        cluster_running = False
        cib_available = False

        check_cmd = "systemctl is-active pacemaker 2>/dev/null"
        success, output = self._execute_command_raw(check_cmd, node, method, user)
        # Check for exact 'active' status (not 'inactive')
        cluster_running = success and output.strip() == "active"

        # Check if cib.xml exists
        cib_check_cmd = f"test -f {self.CIB_PATH} && echo 'exists'"
        success, output = self._execute_command_raw(cib_check_cmd, node, method, user)
        cib_available = success and "exists" in output

        self._cluster_running[node] = cluster_running
        self._cib_available[node] = cib_available

        return cluster_running, cib_available

    def _transform_pcs_for_cib(self, cmd: str) -> str:
        """
        Transform pcs commands to use -f cib.xml for offline cluster queries.
        Only transforms commands that can work with -f flag.
        """
        # Commands that support -f flag for offline queries
        pcs_offline_cmds = [
            "pcs property",
            "pcs resource",
            "pcs stonith",
            "pcs constraint",
        ]

        # F9 (external audit 2026-12-16): replace EVERY matching
        # subcommand. The old loop returned after the first match, so a
        # pipeline like 'pcs property ...; pcs status ...; pcs stonith
        # config' rewrote only 'pcs property' - 'pcs stonith config'
        # still hit the stopped stack, printed nothing and produced a
        # false FAILED 'No STONITH/fencing resources configured' exactly
        # when the cluster is down.
        transformed = None
        for pcs_cmd in pcs_offline_cmds:
            if pcs_cmd in cmd:
                cmd = cmd.replace(pcs_cmd, f"pcs -f {self.CIB_PATH} {pcs_cmd.split()[1]}")
                transformed = cmd

        return transformed  # None when nothing can be transformed

    def _execute_command_raw(
        self,
        cmd: str,
        node: str = None,
        method: str = "ssh",
        user: str = None,
        timeout: int = None,
    ) -> Tuple[bool, str]:
        """Execute a command without fallback logic (internal use).

        All remote execution is delegated to the executor (argv lists,
        no local shell). The local methods run tool-authored commands
        (rule YAML, discovery strings) through executor.run_local_shell -
        the documented exception for pipelines that must run locally.
        `timeout` (seconds, P5) overrides the engine-wide CMD_TIMEOUT -
        None keeps the default.
        """
        effective_timeout = timeout if timeout is not None else self.CMD_TIMEOUT
        try:
            if node and method == "ssh":
                ssh_user = user or os.environ.get("USER", "root")
                # executor.run_ssh passes the command verbatim as a single
                # argv element (no quote escaping) and prefixes 'sudo ' for
                # non-root users, matching the previous behavior here
                return executor.run_ssh(node, cmd, user=ssh_user, timeout=effective_timeout)
            if node and method == "ansible":
                return executor.run_ansible(node, cmd, timeout=effective_timeout)
            # local method (and anything without a node): trusted,
            # tool-authored commands
            return executor.run_local_shell(cmd, timeout=effective_timeout)
        except Exception as e:
            return False, str(e)

    def _execute_command(
        self,
        cmd: str,
        node: str = None,
        method: str = "ssh",
        user: str = None,
        timeout: int = None,
    ) -> Tuple[bool, str]:
        """Execute a command locally, via SSH, or via Ansible.
        Uses pcs -f cib.xml if cluster is not running but cib.xml exists.
        `timeout` (seconds, P5) overrides the engine-wide CMD_TIMEOUT -
        None keeps the default."""
        effective_timeout = timeout if timeout is not None else self.CMD_TIMEOUT

        # For pcs commands, pre-check if cluster is running
        # If not running but cib.xml exists, use -f cib.xml from the start
        if "pcs " in cmd and node:
            cluster_running, cib_available = self._check_cluster_status(node, method, user)

            if not cluster_running and cib_available:
                # Transform pcs command to use -f cib.xml
                transformed_cmd = self._transform_pcs_for_cib(cmd)
                if transformed_cmd:
                    return self._execute_command_raw(
                        transformed_cmd, node, method, user, timeout=effective_timeout
                    )

        # Execute the original command
        return self._execute_command_raw(cmd, node, method, user, timeout=effective_timeout)

    def _parse_output(self, output: str, parser_config: Dict) -> Dict[str, Any]:
        """Parse command output using configured parser."""
        parsed = {}

        if parser_config.get("type") != "regex":
            return {"raw": output}

        patterns = parser_config.get("search_patterns", [])
        flags = re.MULTILINE if parser_config.get("multiline", False) else 0

        for pattern in patterns:
            name = pattern.get("name")
            regex = pattern.get("regex")
            group = pattern.get("group", 0)

            if not name or not regex:
                continue

            try:
                if pattern.get("find_all"):
                    matches = re.findall(regex, output, flags)
                    if matches:
                        # findall with groups returns tuples; collect first non-empty
                        # group from each match (handles alternation patterns)
                        if isinstance(matches[0], tuple):
                            values = []
                            # Nice-to-have (external audit 2026-12-16):
                            # respect the pattern's group: setting - it was
                            # silently ignored, working only because group 1
                            # came first in every pattern so far. A match
                            # whose declared group is empty (alternation)
                            # still falls back to first-non-empty, keeping
                            # the established behavior.
                            if isinstance(group, int) and 1 <= group <= len(matches[0]):
                                for m in matches:
                                    val = m[group - 1] or next((g for g in m if g), None)
                                    if val:
                                        values.append(val)
                            else:
                                for m in matches:
                                    val = next((g for g in m if g), None)
                                    if val:
                                        values.append(val)
                        else:
                            values = [m for m in matches if m]
                        # Deduplicate while preserving order: the same value
                        # legitimately matches several times (e.g. the
                        # majority maker node appears in the echoed
                        # detection line AND in every location constraint) -
                        # joining repeats produced malformed values like
                        # "ndcmm01, ndcmm01" in the reports.
                        values = list(dict.fromkeys(values))
                        parsed[name] = ", ".join(values) if values else None
                    else:
                        parsed[name] = None
                    continue
                match = re.search(regex, output, flags)
                if match:
                    if group == 0:
                        parsed[name] = match.group(0)
                    else:
                        parsed[name] = match.group(group) if group <= len(match.groups()) else None
                else:
                    parsed[name] = None
            except Exception as e:  # noqa: BLE001 - error boundary: one broken pattern must not kill the run
                parsed[name] = None
                parsed[f"{name}_error"] = str(e)
                # R-4 (re-review 2026-12-17): the parse error was
                # silently swallowed - expectations then evaluated the
                # None (not_exists PASSED vacuously, fail-open). Log it;
                # evaluate_expectation fails closed on _error keys.
                logger.warning("search pattern %r failed to parse: %s", name, e)

        return parsed

    def _evaluate_expectation(self, parsed: Dict, expectation: Dict) -> Tuple[bool, str, str]:
        """Evaluate a single expectation against parsed data.

        Returns: (passed, fail_message, pass_message)

        Delegates to rules.operators.evaluate_expectation; kept as a
        method because the unit tests pin the engine-level API.
        """
        return evaluate_expectation(parsed, expectation)

    def _check_command_available(self, cmd: str, node: str, method: str, user: str = None) -> tuple:
        """
        Quick check if any command in a pipeline/fallback chain is available.
        Returns (available: bool, reason: str, missing: list)
        - missing: the command names that are absent (M1.4: structured,
          consumers no longer sniff the message prose)

        Handles:
        - Simple commands: 'SAPHanaSR-showAttr'
        - Pipelines: 'cmd1 | grep foo'
        - Fallbacks: 'cmd1 || cmd2' (if cmd1 not available, check cmd2)
        - Multi-line scripts with comments
        - Shell constructs (if/for/while)
        """
        builtins = [
            "grep",
            "cat",
            "echo",
            "awk",
            "sed",
            "head",
            "tail",
            "cut",
            "tr",
            "sort",
            "timeout",
            "if",
            "for",
            "while",
            "then",
            "else",
            "fi",
            "do",
            "done",
            "case",
            "esac",
            "ls",
            "test",
            "[",
        ]

        def extract_cmd_name(cmd_part: str) -> str:
            """Extract the primary command name from a command string."""
            # Remove leading whitespace
            cmd_part = cmd_part.strip()

            # Skip empty parts
            if not cmd_part:
                return ""

            # For multi-line commands, find first non-comment, non-empty line
            lines = cmd_part.split("\n")
            for line in lines:
                line = line.strip()
                if line and not line.startswith("#"):
                    # Split on pipe to get first command in pipeline
                    first_part = line.split("|")[0].split(";")[0].split("&&")[0].strip()
                    # Get the command name (first word)
                    cmd_name = first_part.split()[0] if first_part else ""
                    if cmd_name and not cmd_name.startswith("#"):
                        # Handle variable assignments: VAR=$(cmd ...) or VAR=val cmd
                        if "=" in cmd_name:
                            # VAR=$(cmd ...) - extract command from subshell
                            after_eq = cmd_name.split("=", 1)[1]
                            if after_eq.startswith("$("):
                                cmd_name = after_eq[2:].rstrip(")")
                            elif after_eq.startswith("`"):
                                cmd_name = after_eq[1:].rstrip("`")
                            else:
                                # VAR=value (no command), skip to next line
                                continue
                        return cmd_name
            return ""

        # Split on '||' to handle fallback commands
        fallback_parts = cmd.split("||")

        for part in fallback_parts:
            cmd_name = extract_cmd_name(part)

            # Skip empty command names
            if not cmd_name:
                continue

            # Skip check for built-in commands and common utilities
            if cmd_name in builtins or cmd_name.startswith("/"):
                return True, "builtin/path", []

            # Check if command exists (locally or on remote node).
            # P1 (review round 2): probe results are cached per run,
            # keyed (node, method, user, command) like _cluster_running
            # - every rule used to re-open an SSH session for the same
            # probe. MISS results are cached too: a remote command's
            # availability does not change mid-run, and the misses are
            # exactly the repeated per-rule cost. Cleared by
            # reset_run_state (C14).
            probe_key = (node, method, user, cmd_name)
            if probe_key in self._command_probe_cache:
                cached = self._command_probe_cache[probe_key]
                return (
                    (True, f"{cmd_name} available", [])
                    if cached
                    else (
                        False,
                        f"Commands not found on {node}: {cmd_name}",
                        [cmd_name],
                    )
                )

            check_cmd = f"command -v {cmd_name} >/dev/null 2>&1 && echo 'OK' || echo 'MISSING'"
            success, output = self._execute_command(check_cmd, node, method, user)

            if not success:
                # F10 (external audit 2026-12-16): a failed probe is a
                # TRANSPORT failure (the probe itself always exits 0 -
                # it echoes OK or MISSING). It used to fall through to
                # "Commands not found on {node}", masking an unreachable
                # node as a not-applicable skip (SKIPPED instead of the
                # truthful ERROR). Uncached: transport state can change
                # mid-run; let the real command produce the verdict.
                return True, "probe unreachable", []

            if success and "OK" in output:
                self._command_probe_cache[probe_key] = True
                return True, f"{cmd_name} available", []
            if success:
                # echo MISSING - the probe answered; the command is absent
                self._command_probe_cache[probe_key] = False

        # If we get here, either all commands were builtins (which is fine) or none were found
        all_cmds = [extract_cmd_name(p) for p in fallback_parts if extract_cmd_name(p)]
        if not all_cmds:
            # All commands were builtins/shell constructs
            return True, "shell script", []
        return False, f"Commands not found on {node}: {', '.join(all_cmds)}", all_cmds

    def _run_check_on_node(  # pylint: disable=unknown-option-value,too-many-positional-arguments
        self,
        rule: RuleDefinition,
        node: str,
        method: str,
        user: str = None,
        sos_base: str = None,
    ) -> CheckResult:
        """Run a single check on a specific node.

        Wraps the implementation to annotate fallback provenance: results
        whose data came from the live-to-archive fallback say so.
        """
        self._tl.used_sosreport_fallback = False
        result = self._run_check_on_node_impl(rule, node, method, user, sos_base)
        if getattr(self._tl, "used_sosreport_fallback", False):
            suffix = "(data from SOSreport - live unavailable)"
            result.message = f"{result.message} {suffix}" if result.message else suffix
            # details is always a dict: CheckResult.__post_init__ normalizes
            result.details["data_source"] = "sosreport-fallback"
        return result

    def _run_check_on_node_impl(  # pylint: disable=unknown-option-value,too-many-positional-arguments
        self,
        rule: RuleDefinition,
        node: str,
        method: str,
        user: str = None,
        sos_base: str = None,
    ) -> CheckResult:
        """Run a single check on a specific node."""
        source_defs = rule.source_definitions

        # Get data based on access method
        if method == "sosreport":
            if not sos_base:
                # A sosreport-preferred node without an archive must SKIP.
                # Falling through to the live command executes it LOCALLY
                # on the admin machine (method 'sosreport' matches none of
                # the ssh/ansible branches in _execute_command) and reports
                # the workstation's data as the node's result (review
                # round 2, C26).
                return CheckResult(
                    check_id=rule.check_id,
                    description=rule.description,
                    status=CheckStatus.SKIPPED,
                    severity=Severity.INFO,
                    message="SOSreport analysis requested but no sosreport archive available for this node",
                    node=node,
                )
            success, output = self._collect_from_sosreport(rule, node, sos_base)
        else:
            cmd = source_defs.get("live_cmd")
            if not cmd:
                return CheckResult(
                    check_id=rule.check_id,
                    description=rule.description,
                    status=CheckStatus.SKIPPED,
                    severity=Severity[rule.severity],
                    message="No live command defined",
                    node=node,
                )

            # Pre-flight check: verify primary command is available
            preflight = source_defs.get("preflight_check", True)
            data_collected = False
            if preflight:
                cmd_available, reason, missing_cmds = self._check_command_available(
                    cmd, node, method, user
                )
                if not cmd_available:
                    # Missing command on the node does not skip the check
                    # when the SOSreport has the data (live preferred,
                    # archive fills the gaps per check)
                    fb_output = self._try_sosreport_fallback(rule, node, sos_base)
                    if fb_output is not None:
                        success, output = True, fb_output
                        data_collected = True
                    else:
                        return CheckResult(
                            check_id=rule.check_id,
                            description=rule.description,
                            status=CheckStatus.SKIPPED,
                            severity=Severity[rule.severity],
                            message=f"Skipped: {reason}",
                            node=node,
                            # M1.4 (five-pillar review): structured, so
                            # consumers cannot drift on message wording
                            details={"missing_commands": missing_cmds},
                        )

            if not data_collected:
                # P5 (review round 2): an optional per-rule timeout in
                # source_definitions replaces the global CMD_TIMEOUT for
                # this rule's collection; the whole SSH session is what
                # it bounds. Rules without the key keep the existing
                # call shape (keyword-free), so monkeypatched executors
                # in tests keep working.
                rule_timeout = rule.source_definitions.get("timeout")
                if rule_timeout is not None:
                    success, output = self._execute_command(
                        cmd, node, method, user, timeout=rule_timeout
                    )
                else:
                    success, output = self._execute_command(cmd, node, method, user)
                self._record_method(node, method)
                if not success:
                    # Live collection failed - the archive is the fallback
                    fb_output = self._try_sosreport_fallback(rule, node, sos_base)
                    if fb_output is not None:
                        success, output = True, fb_output

        if not success:
            # For custom checks in SOSreport mode, let the check handler
            # decide what to do (e.g. reconstruct data from alternate files)
            custom_check = rule.validation_logic.get("custom_check")
            if custom_check and method == "sosreport":
                output = ""
            elif method == "sosreport" and (
                "File not found" in output
                or "No files matching" in output
                or "No sosreport directory" in output
                or "File is empty" in output
            ):
                # Missing file in sosreport = data not collected, not an error
                # (same for a missing per-node report directory, a C7
                # resolution failure)
                return CheckResult(
                    check_id=rule.check_id,
                    description=rule.description,
                    status=CheckStatus.SKIPPED,
                    severity=Severity.INFO,
                    message="Data not available in SOSreport",
                    node=node,
                )
            else:
                detail = (
                    output[:500].strip()
                    if output and output.strip()
                    else (
                        "command produced no output (service down or command "
                        "unavailable on this node)"
                    )
                )
                return CheckResult(
                    check_id=rule.check_id,
                    description=rule.description,
                    status=CheckStatus.ERROR,
                    severity=Severity[rule.severity],
                    message=f"Failed to get data: {detail}",
                    node=node,
                )

        # Parse output
        parsed = self._parse_output(output, rule.parser)

        # Handle detection-type checks (e.g., CHK_CLUSTER_TYPE)
        validation = rule.validation_logic

        # Detection and custom checks dispatch through the handler
        # registry (handlers/__init__.py): a new mechanism is a new
        # module plus a registry entry, not an edit here
        handler = resolve_handler(rule.validation_logic)
        if handler is not None:
            return handler(self, rule, parsed, node, output)

        # Evaluate expectations
        expectations = validation.get("expectations", [])
        match_mode = validation.get("match_mode", "all")  # 'all' (default) or 'any'

        failed_expectations = []
        passed_expectations = []
        info_messages = []  # Collect informational messages from passing expectations
        for exp in expectations:
            passed, message, pass_msg = self._evaluate_expectation(parsed, exp)
            if not passed:
                failed_expectations.append(
                    {
                        "key": exp.get("key"),
                        "severity": exp.get("severity", rule.severity),
                        "message": message,
                    }
                )
            else:
                passed_expectations.append(exp)
                if pass_msg:
                    info_messages.append(pass_msg)

        # match_mode: any - pass if at least one expectation passes
        # match_mode: all (default) - fail if any expectation fails
        check_failed = False
        if match_mode == "any":
            # Pass if ANY expectation passed
            check_failed = len(passed_expectations) == 0
        else:
            # Fail if ANY expectation failed
            check_failed = len(failed_expectations) > 0

        if check_failed:
            # Highest severity among the FAILED expectations - not the
            # rule's own severity as an implicit floor (review round 2,
            # C9): a rule may be declared CRITICAL overall while single
            # expectations declare WARNING (CHK_NODE_STATUS standby).
            # Starting from the rule severity would make the per-
            # expectation severity config dead. Expectations without
            # their own severity already inherited rule.severity above.
            max_severity = "INFO"
            for fe in failed_expectations:
                if fe["severity"] == "CRITICAL":
                    max_severity = "CRITICAL"
                    break
                if fe["severity"] == "WARNING":
                    max_severity = "WARNING"

            # In non-strict mode, downgrade optional checks from CRITICAL to WARNING
            if rule.optional and not self.strict_mode and max_severity == "CRITICAL":
                max_severity = "WARNING"

            return CheckResult(
                check_id=rule.check_id,
                description=rule.description,
                status=CheckStatus.FAILED,
                severity=Severity[max_severity],
                message="; ".join(fe["message"] for fe in failed_expectations),
                details={
                    "parsed": parsed,
                    "failed": failed_expectations,
                    "optional": rule.optional,
                },
                node=node,
            )

        # Build result message - include info messages if any
        result_message = "All checks passed"
        if info_messages:
            result_message = "; ".join(info_messages)

        return CheckResult(
            check_id=rule.check_id,
            description=rule.description,
            status=CheckStatus.PASSED,
            severity=Severity[rule.severity],
            message=result_message,
            details={"parsed": parsed, "info_messages": info_messages},
            node=node,
        )
