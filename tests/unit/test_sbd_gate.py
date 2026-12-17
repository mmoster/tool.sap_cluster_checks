"""The sbd_fencing_in_use gate (CHK_SBD_WATCHDOG dispatch gating).

A CRITICAL rule that never ran was the biggest cluster-safety gap;
ungated it also would warn about missing SBD on clusters that fence
via fence_aws/fence_xvm. The gate opens only when SBD is actually in
use: a fence_sbd/external/sbd stonith device in the collected
resources, an SBD config in a sosreport archive, or one on the local
node.
"""

from pathlib import Path
from types import SimpleNamespace

from sap_cluster_checks.cli import ClusterHealthCheck


def _check(rules_rc=None, nodes=None, local_sbd=False, monkeypatch=None):
    check = ClusterHealthCheck.__new__(ClusterHealthCheck)
    if rules_rc is None:
        check.rules_engine = None
    else:
        check.rules_engine = SimpleNamespace(get_cluster_resources_config=lambda: rules_rc)
    check.access_config = SimpleNamespace(nodes=nodes or {})
    if local_sbd:
        # pretend the machine running the tool has its own SBD config -
        # only a LOCAL cluster node may make that open the gate (F-13)
        monkeypatch.setattr(Path, "exists", lambda self: str(self) == "/etc/sysconfig/sbd")
    else:
        # the local-node probe must not fire on the test workstation
        monkeypatch.setattr(Path, "exists", lambda self: str(self) != "/etc/sysconfig/sbd")
    return check


def test_gate_closed_for_fence_aws_clusters(tmp_path, monkeypatch):
    check = _check(
        rules_rc={"stonith": {"raw": "Resource: rsc_fence_aws (stonith:fence_aws)"}},
        monkeypatch=monkeypatch,
    )
    assert check._detect_sbd_fencing_in_use() is False


def test_gate_opens_for_fence_sbd_in_stonith(monkeypatch):
    check = _check(
        rules_rc={"stonith": {"raw": "Resource: rsc_sbd (class=stonith type=fence_sbd)"}},
        monkeypatch=monkeypatch,
    )
    assert check._detect_sbd_fencing_in_use() is True


def test_gate_opens_for_legacy_external_sbd(monkeypatch):
    check = _check(
        rules_rc={"stonith": {"raw": "Resource: sbd_stonith (stonith:external/sbd)"}},
        monkeypatch=monkeypatch,
    )
    assert check._detect_sbd_fencing_in_use() is True


def test_gate_opens_for_sosreport_sbd_config(tmp_path, monkeypatch):
    sos = tmp_path / "sosreport-node1-123"
    (sos / "etc" / "sysconfig").mkdir(parents=True)
    (sos / "etc" / "sysconfig" / "sbd").write_text('SBD_DEVICE="/dev/mapper/sbd"\n')
    check = _check(
        rules_rc={"stonith": {"raw": ""}},
        nodes={"node1": {"sosreport_path": str(sos)}},
        monkeypatch=monkeypatch,
    )
    assert check._detect_sbd_fencing_in_use() is True


def test_gate_closed_without_any_sbd_signal(monkeypatch):
    check = _check(
        rules_rc={"stonith": {"raw": ""}},
        nodes={"node1": {}},
        monkeypatch=monkeypatch,
    )
    assert check._detect_sbd_fencing_in_use() is False


def test_gate_ignores_workstation_sbd_in_ssh_mode(monkeypatch):
    """F-13 (re-review 2026-12-17): in SSH mode the workstation is not a
    cluster node. Its own /etc/sysconfig/sbd (a leftover dev install,
    say) used to open the gate and run CHK_SBD_WATCHDOG against
    wrong-host data."""
    check = _check(
        rules_rc={"stonith": {"raw": ""}},
        nodes={"node1": {"preferred_method": "ssh"}},
        local_sbd=True,
        monkeypatch=monkeypatch,
    )
    assert check._detect_sbd_fencing_in_use() is False


def test_gate_uses_local_sbd_when_a_node_is_local(monkeypatch):
    """F-13: local mode runs ON a cluster node - its /etc/sysconfig/sbd
    is real cluster data and still opens the gate."""
    check = _check(
        rules_rc={"stonith": {"raw": ""}},
        nodes={"node1": {"preferred_method": "local"}},
        local_sbd=True,
        monkeypatch=monkeypatch,
    )
    assert check._detect_sbd_fencing_in_use() is True
