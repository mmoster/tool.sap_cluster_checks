"""Per-step listing counts (F-7, re-review 2026-12-17).

The 'Steps completed' listing counted every FAILED status as 'failed',
including WARNING/INFO findings - contradicting the shared count rule
(summarize_check_results, C28/B11) used by the run summary and the PDF.
"""

from types import SimpleNamespace

from sap_cluster_checks.lib.run_summary import _print_steps_listing
from sap_cluster_checks.rules.engine import CheckStatus, Severity


def _r(check_id, status, severity):
    return SimpleNamespace(
        check_id=check_id, status=status, severity=severity, message="m", node="n1"
    )


def test_warning_findings_are_not_listed_as_failed(capsys):
    check = SimpleNamespace(
        access_config=None,
        dispatch=SimpleNamespace(
            get_all_check_ids=lambda step: (
                ["CHK_A", "CHK_B", "CHK_C"] if step == "pacemaker" else []
            )
        ),
        check_results=[
            _r("CHK_A", CheckStatus.PASSED, Severity.INFO),
            _r("CHK_B", CheckStatus.FAILED, Severity.WARNING),
            _r("CHK_C", CheckStatus.FAILED, Severity.CRITICAL),
        ],
    )

    _print_steps_listing(check, {"pacemaker": True}, [])

    out = capsys.readouterr().out
    assert "[1/3] Pacemaker/Corosync (1 failed, 1 warning)" in out
