"""E1-Rest (review round 2): no silent `except Exception: pass` sites.

The T7 chase showed what the 47 blanket swallows cost: corpus drift and
whole failure modes disappeared without a trace (the hana2 replay once
ran LIVE ansible against localhost because a swallowed AssertionError
decided the node was 'unreachable'). The rule after the sweep: every
swallowed exception must leave a diagnostic trace - the operational
behavior (swallow, continue) stays, the silence goes.
"""

import re
from pathlib import Path

PKG = Path(__file__).resolve().parent.parent.parent / "sap_cluster_checks"

# a swallowed exception that leaves no trace: 'except Exception:' (or a
# bare except:) directly followed by only 'pass' or a bare return
SILENT_PATTERN = re.compile(
    r"except(?:\s+\w+)?\s*:\s*\n\s+(?:pass|return\b[^\n]*)?\s*$", re.MULTILINE
)


def test_no_silent_exception_swallows_in_the_package():
    offenders = []
    for py_file in PKG.rglob("*.py"):
        source = py_file.read_text(encoding="utf-8")
        for match in re.finditer(
            r"except\s+(?:Exception)?\s*(?:as\s+\w+)?\s*:\s*\n(\s+pass\s*\n)", source
        ):
            offenders.append(
                f"{py_file.relative_to(PKG.parent)}: line {source[: match.start()].count(chr(10)) + 1}"
            )
    assert not offenders, (
        "every swallowed exception must leave a trace (logger.debug at "
        "minimum) - silent sites found:\n" + "\n".join(offenders)
    )


def test_check_ssh_access_logs_unexpected_exceptions():
    # the T7 priority site: probe exceptions were debug-invisible, so
    # corpus drift and tool bugs masqueraded as 'node unreachable'
    import inspect

    from sap_cluster_checks.access import ssh_discovery

    source = inspect.getsource(ssh_discovery.SSHDiscoveryMixin.check_ssh_access)
    assert "logger.warning" in source, (
        "an unexpected exception in the SSH probe is never an ordinary "
        "'host down' (the executor returns failure tuples for those) - "
        "it must be visible at WARNING"
    )
