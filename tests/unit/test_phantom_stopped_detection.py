"""Phantom-stopped detection (finding 14).

When a scale-out worker is put in standby, SAPHanaController does not
actually stop the HANA instance but the RA reports Stopped anyway -
HANA then runs unmanaged. detect_phantom_stopped_resources cross-checks
the standby node list against the per-node HANA process state and
injects a synthetic WARNING on CHK_RESOURCE_STATUS.
"""

from types import SimpleNamespace

from tool.sap_cluster_checks.lib.steps import detect_phantom_stopped_resources
from tool.sap_cluster_checks.rules.engine import CheckStatus, Severity


def _result(node, hana_running, check_id="CHK_HANA_INSTALLED"):
    return SimpleNamespace(
        check_id=check_id,
        node=node,
        details={"parsed": {"hana_running": hana_running}},
    )


def _check(standby, state, install_results):
    return SimpleNamespace(
        _standby_nodes=standby,
        _hana_resource_state=state,
        _install_results=install_results,
        check_results=[],
    )


def test_standby_with_running_hana_injects_warning():
    check = _check(
        standby=["dc2hana2"],
        state="running",
        install_results=[
            _result("dc1hana1", "yes"),
            _result("dc2hana2", "yes"),  # standby BUT HANA processes up
        ],
    )
    detect_phantom_stopped_resources(check)
    assert len(check.check_results) == 1
    r = check.check_results[0]
    assert r.check_id == "CHK_RESOURCE_STATUS"
    assert r.status == CheckStatus.FAILED
    assert r.severity == Severity.WARNING
    assert "dc2hana2" in r.message
    assert "still running" in r.message


def test_standby_with_stopped_hana_no_warning():
    check = _check(
        standby=["dc2hana2"],
        state="running",
        install_results=[
            _result("dc1hana1", "yes"),
            _result("dc2hana2", "no"),  # standby and HANA actually stopped
        ],
    )
    detect_phantom_stopped_resources(check)
    assert check.check_results == []


def test_no_standby_no_warning():
    check = _check(
        standby=[],
        state="running",
        install_results=[_result("dc1hana1", "yes")],
    )
    detect_phantom_stopped_resources(check)
    assert check.check_results == []


def test_resource_fully_stopped_state_skips_detection():
    """With the whole resource stopped the RA claim is expected, not phantom."""
    check = _check(
        standby=["dc2hana2"],
        state="stopped",
        install_results=[_result("dc2hana2", "yes")],
    )
    detect_phantom_stopped_resources(check)
    assert check.check_results == []
