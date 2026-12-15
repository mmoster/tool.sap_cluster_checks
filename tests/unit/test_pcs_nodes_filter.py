"""Phantom node 'with': when crm_node -l failed, the 'pcs status nodes'
fallback split every line into words, and 'Standby with resource(s)
running:' contributed the node 'with' (a valid hostname shape) - seen
live on hana2_cluster, where checks then SKIPPED on node 'with'.

The filter runs locally through bash on the real RHEL 9 output."""

import shutil
import subprocess

import pytest

from sap_cluster_checks.access.ssh_discovery import PCS_STATUS_NODES_FILTER

# Real output, hana-03 (pcs 0.11, RHEL 9.6), 2026-12-16
REAL = """Pacemaker Nodes:
 Online: hana-03 hana-04
 Standby:
 Standby with resource(s) running:
 Maintenance:
 Offline:
Pacemaker Remote Nodes:
 Online:
 Standby:
 Standby with resource(s) running:
 Maintenance:
 Offline:
"""

pytestmark = pytest.mark.skipif(not shutil.which("bash"), reason="needs bash")


def _filter(text):
    p = subprocess.run(
        ["bash", "-c", PCS_STATUS_NODES_FILTER], input=text, capture_output=True, text=True
    )
    # grep -v exits 1 when no node is left: 'no result', the discovery
    # then tries the next method
    assert p.returncode in (0, 1), p.stderr
    return p.stdout.split()


def test_real_output_yields_only_the_members():
    assert _filter(REAL) == ["hana-03", "hana-04"]


def test_every_status_category_contributes_its_nodes():
    text = (
        "Pacemaker Nodes:\n Online: n1 n2\n Standby: n3\n"
        " Standby with resource(s) running: n4\n Maintenance: n5\n Offline: n6\n"
    )
    assert _filter(text) == ["n1", "n2", "n3", "n4", "n5", "n6"]


def test_label_words_never_become_nodes():
    nodes = _filter(REAL.replace("Online: hana-03 hana-04", "Online:"))
    assert nodes == []
    assert "with" not in _filter(REAL)


def test_both_discovery_paths_use_the_filter():
    import inspect

    from sap_cluster_checks.access import ssh_discovery

    src = inspect.getsource(ssh_discovery)
    assert src.count("pcs status nodes | {PCS_STATUS_NODES_FILTER}") == 2
    assert "tr ' ' '\\\\n' | grep -v -E '^$|Online" not in src
