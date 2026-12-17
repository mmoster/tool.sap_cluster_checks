"""SOSreport machinery of the rules engine.

SosreportMixin: node-directory resolution (token-boundary matching -
THE single resolver behind every reader, review round 2 C7/A3), the
local runner for sos_cmd pipelines against archive files, the file
readers, and the per-rule collect chain (sos_path -> sos_cmd ->
alternates) plus _try_sosreport_fallback, the entry point the
per-node execution uses after a live-collection failure.

Reads only; never modifies anything.
"""

import logging
import re
import shlex
from pathlib import Path
from typing import Optional, Tuple

from .models import RuleDefinition

logger = logging.getLogger(__name__)

# R-7 (re-review 2026-12-17): shared capped read for untrusted archive
# files. Keeps the F5 empty-file failure semantics.
MAX_SOS_READ = 64 * 1024 * 1024


def _read_capped(path, max_bytes: int = None) -> Tuple[bool, str]:
    """Read a file up to max_bytes (default: the module cap); (False,
    reason) on empty or oversize."""
    if max_bytes is None:
        max_bytes = MAX_SOS_READ
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        content = f.read(max_bytes + 1)
    if len(content) > max_bytes:
        return False, f"File exceeds the {max_bytes // (1024 * 1024)} MiB read cap: {path}"
    if not content.strip():
        # F5 (external audit 2026-12-16): an existing-but-empty capture
        # is not data - fail like a missing file so the consumer's
        # "Data not available in SOSreport" skip picks it up.
        return False, f"File is empty: {path}"
    return True, content


class SosreportMixin:
    """Offline analysis: resolve, read, and collect from SOSreports."""

    def _sosreport_dir_for_node(self, sos_base: Path, node: str) -> Optional[Path]:
        """Resolve the sosreport directory for `node` under `sos_base`.

        THE single implementation behind _run_sos_cmd, _read_sosreport
        and _resolve_node_sosreport_dir - previously three drifting
        copies (review round 2, C7/A3), all matching by bare substring:
        node 'hana1' resolved 'sosreport-hana10-...' and silently read
        the wrong node's data.

        Precedence:
        1. sos_base is itself a sosreport (contains etc/) - single-report
           mode: one archive covers the whole analysis
        2. an exact name match <sos_base>/<node>
        3. directories whose name contains the node as a delimited token
           (dash/underscore/dot or string boundary); newest capture wins
           if several exist (iterdir order is filesystem-dependent)
        """
        if (sos_base / "etc").exists():
            return sos_base
        if not sos_base.is_dir():
            return None
        exact = sos_base / node
        if exact.is_dir():
            return exact
        token = re.escape(node)
        pattern = re.compile(rf"(?:^|[._-]){token}(?:[._-]|$)")
        candidates = sorted(
            (item for item in sos_base.iterdir() if item.is_dir() and pattern.search(item.name)),
            reverse=True,
        )
        return candidates[0] if candidates else None

    def _run_sos_cmd(
        self, sos_cmd: str, sos_cmd_file: str, node: str, sos_base: str
    ) -> Tuple[bool, str]:
        """Run a local command using a file from the sosreport.

        This allows running commands like 'pcs -f {file} resource config'
        where {file} is replaced with the full path to a file in the sosreport.
        """
        import glob as glob_module
        import shutil

        # Check if the command tool exists locally
        cmd_tool = sos_cmd.split()[0]
        if not shutil.which(cmd_tool):
            return False, f"Command '{cmd_tool}' not found locally"

        # Find the file in the sosreport
        sos_base_path = Path(sos_base)

        # Determine the node's sosreport directory (shared resolver,
        # token-boundary matching - see _sosreport_dir_for_node)
        node_sos = self._sosreport_dir_for_node(sos_base_path, node)
        if node_sos is None:
            return False, f"No sosreport directory for node '{node}' under {sos_base}"

        # Find the file (supports glob patterns)
        if "*" in sos_cmd_file or "?" in sos_cmd_file:
            pattern = str(node_sos / sos_cmd_file)
            # Nice-to-have (external audit 2026-12-16): sorted for a
            # deterministic pick between archive snapshots
            matches = sorted(glob_module.glob(pattern))
            if not matches:
                return False, f"No files matching pattern: {pattern}"
            file_path = matches[0]
        else:
            file_path = str(node_sos / sos_cmd_file)
            if not Path(file_path).exists():
                return False, f"File not found: {file_path}"

        # Replace {file} placeholder with the shell-quoted path: the path
        # derives from sosreport extraction names (filesystem input) and
        # the command runs through a local shell. shlex.quote leaves
        # clean paths unchanged and quotes paths with spaces/metacharacters.
        full_cmd = sos_cmd.replace("{file}", shlex.quote(file_path))

        # Execute locally (trusted pipeline through the unified executor;
        # its internal error boundary turns timeouts and failures into
        # (False, reason) tuples - no outer timeout handler needed)
        try:
            from .. import executor

            return executor.run_local_shell(full_cmd, timeout=self.CMD_TIMEOUT)
        except Exception as e:
            return False, str(e)

    def _read_sosreport(self, sos_path: str, node: str, sos_base: str) -> Tuple[bool, str]:
        """Read data from SOSreport directory."""
        import glob as glob_module

        # R-7 (re-review 2026-12-17): the node name comes from saved
        # config / archive content and ends up in a path join - the
        # same S4 plausibility rule as every other hostname source
        from ..executor import valid_hostname

        if not valid_hostname(node):
            return False, f"Implausible node name '{node}'"

        sos_base_path = Path(sos_base)

        # Resolve the node's sosreport directory (shared resolver,
        # token-boundary matching - see _sosreport_dir_for_node)
        node_sos = self._sosreport_dir_for_node(sos_base_path, node)
        if node_sos is None:
            return False, f"No sosreport directory for node '{node}' under {sos_base}"

        # R-7: untrusted archive files are read with a size cap - a
        # crafted 'file' could make the process read gigabytes
        MAX_READ = 64 * 1024 * 1024

        # Check if sos_path contains glob patterns
        if "*" in sos_path or "?" in sos_path:
            # Use glob to find matching files
            pattern = str(node_sos / sos_path)
            # Nice-to-have (external audit 2026-12-16): sorted for a
            # deterministic pick - glob order is filesystem-dependent and
            # decided nondeterministically between archive snapshots
            matches = sorted(glob_module.glob(pattern))
            if matches:
                # Use first matching file
                try:
                    return _read_capped(matches[0], MAX_READ)
                except Exception as e:
                    return False, str(e)
            return False, f"No files matching pattern: {pattern}"

        file_path = node_sos / sos_path
        if file_path.exists():
            try:
                return _read_capped(file_path, MAX_READ)
            except Exception as e:
                return False, str(e)

        return False, f"File not found: {file_path}"

    def _resolve_node_sosreport_dir(self, node: str) -> Optional[Path]:
        """Resolve the SOSreport directory for a given node.

        Looks up the node's sosreport_path from access_config, then resolves
        it to the actual directory containing etc/, sos_commands/, etc.
        """
        nodes = self.access_config.get("nodes", {})
        node_info = nodes.get(node, {})
        sos_base = node_info.get("sosreport_path") or self.access_config.get("sosreport_directory")
        if not sos_base:
            return None

        sos_base_path = Path(sos_base)
        # Shared resolver with token-boundary matching (C7/A3) - see
        # _sosreport_dir_for_node for the precedence rules.
        return self._sosreport_dir_for_node(sos_base_path, node)

    def _collect_from_sosreport(
        self, rule: RuleDefinition, node: str, sos_base: str
    ) -> Tuple[bool, str]:
        """Collect a rule's data from the SOSreport chain.

        Order: sos_path (captured output) -> sos_cmd (e.g. pcs -f cib.xml
        fallback) -> sos_path_alternates. Returns (success, output).
        """
        source_defs = rule.source_definitions
        sos_path = source_defs.get("sos_path")
        alternates = source_defs.get("sos_path_alternates", [])
        sos_cmd = source_defs.get("sos_cmd")
        sos_cmd_file = source_defs.get("sos_cmd_file")

        success = False
        output = ""

        # Try sos_path first (has actual SOSreport data, e.g. crm_mon output)
        if sos_path:
            success, output = self._read_sosreport(sos_path, node, sos_base)
            self._record_method(node, "sosreport")

        # If sos_path failed/missing, try sos_cmd (pcs -f cib.xml fallback)
        if not success or (success and output.strip().startswith("Error:")):
            if sos_cmd and sos_cmd_file:
                cmd_success, cmd_output = self._run_sos_cmd(sos_cmd, sos_cmd_file, node, sos_base)
                if cmd_success and cmd_output.strip():
                    success, output = cmd_success, cmd_output
                    # Only mark as used_cib_xml if a sos_path was defined but
                    # failed (true fallback = cluster was likely stopped).
                    # If no sos_path exists, sos_cmd is the primary source
                    # by design (e.g. CHK_CLUSTER_TYPE) - not a fallback.
                    if sos_path:
                        self._used_cib_xml = True
                    self._record_method(node, "sosreport")
                else:
                    # M4: the sos_cmd fallback's failure reason must not
                    # vanish behind the sos_path error
                    logger.debug(
                        "sos_cmd fallback failed on %s: %s", node, cmd_output.strip()[-200:]
                    )

        # Try file alternates as last resort
        if not success or (success and output.strip().startswith("Error:")):
            for alt_path in alternates:
                alt_success, alt_output = self._read_sosreport(alt_path, node, sos_base)
                if alt_success and not alt_output.strip().startswith("Error:"):
                    success, output = alt_success, alt_output
                    break

        return success, output

    def _try_sosreport_fallback(
        self, rule: RuleDefinition, node: str, sos_base: str
    ) -> Optional[str]:
        """Archive fallback after a live-collection failure.

        Live SSH is the preferred source; when a check's live command is
        unavailable or fails and the node has an SOSreport, the check runs
        on the archive data instead. Returns the output string when the
        archive yielded usable data, None otherwise.
        """
        if not sos_base:
            return None
        success, output = self._collect_from_sosreport(rule, node, sos_base)
        if success and output.strip() and not output.strip().startswith("Error:"):
            self._record_method(node, "sosreport")
            self._tl.used_sosreport_fallback = True
            return output
        return None
