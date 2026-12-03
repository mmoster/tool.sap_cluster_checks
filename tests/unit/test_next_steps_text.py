"""Golden-text pins for the next-steps advice (Stage 5 of the
consolidation).

The advice text contains command lines indented by exactly 4 spaces
INSIDE triple-quoted strings - the same shape that a mechanical dedent
corrupted during sap_hana_healthcheck's cli split (whole-branch review
finding: string content must never be dedented with the code). These
pins freeze the text verbatim before and after the extraction.
"""

from types import SimpleNamespace

from tool.sap_cluster_checks.cli import ClusterHealthCheck


def _check_with(results):
    check = ClusterHealthCheck.__new__(ClusterHealthCheck)
    check.check_results = results
    check.access_config = None
    check.config_dir = None
    check._hana_resource_state = "unknown"
    check._hana_installed = True
    return check


from tool.sap_cluster_checks.rules.engine import CheckStatus, Severity


class _R:
    def __init__(self, status, severity, message, check_id="CHK_X", node="n1"):
        self.status = getattr(status, "value", status) and status
        self.severity = severity
        self.message = message
        self.check_id = check_id
        self.node = node
        self.details = {}


def test_access_failed_hints(tmp_path, capsys):
    _check_with([])._print_next_steps({})
    out = capsys.readouterr().out
    assert (
        "    ./sap_cluster_checks.py --debug hana01    # Debug with specific node"
        in out
    ), "4-space indented command lines inside literals must survive verbatim"
    assert (
        "    ./sap_cluster_checks.py -s /path/to/sos   # Use SOSreports instead"
        in out
    )


def test_common_commands(tmp_path, capsys):
    _check_with([])._print_next_steps({"access": True})
    out = capsys.readouterr().out
    assert "NEXT STEPS" in out


def test_critical_block(tmp_path, capsys):
    results = [_R(CheckStatus.FAILED, Severity.CRITICAL, "STONITH not configured")]
    _check_with(results)._print_next_steps({"access": True})
    out = capsys.readouterr().out
    assert "CRITICAL" in out
