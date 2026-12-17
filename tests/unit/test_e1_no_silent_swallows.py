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


def test_check_ssh_access_logs_unexpected_exceptions(monkeypatch, caplog):
    # the T7 priority site: probe exceptions were debug-invisible, so
    # corpus drift and tool bugs masqueraded as 'node unreachable'.
    # S-2 (re-review 2026-12-17): behavior test - an executor that
    # RAISES (never its contract; ordinary failures come back as
    # tuples) surfaces as WARNING and (False, None), not silence.
    import logging

    from sap_cluster_checks.access import ssh_discovery

    class Disc(ssh_discovery.SSHDiscoveryMixin):
        SSH_TIMEOUT = 5

        def _is_port_open(self, hostname, port=22, timeout=2):
            return False  # skip the socket pre-check

    def boom(host, cmd, user=None, **kwargs):
        raise RuntimeError("probe exploded")

    monkeypatch.setattr(ssh_discovery.executor, "run_ssh", boom)
    with caplog.at_level(logging.WARNING, logger="sap_cluster_checks.access.ssh_discovery"):
        reachable, found_user = Disc().check_ssh_access("hana-03", user="root")
    assert (reachable, found_user) == (False, None)
    assert "probe exploded" in caplog.text, "the unexpected exception is visible at WARNING"
