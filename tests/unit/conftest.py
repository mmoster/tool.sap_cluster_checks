"""Shared test harness (T10, review round 2).

The mini-host pattern for mixin tests - a host object carrying a
SimpleNamespace config plus the right debug/timeout fields - was
hand-rolled per test file (three slightly different _Host classes and
one sys.path hack to import a sibling constant). The factories here are
THE shared versions; test files build closures (fake executors,
redefinable methods) on top, exactly as before - only the boilerplate
init is centralized.

Sibling helpers (ssh_replay, test_rules_sosreport_fallback constants) import
natively through the pyproject pythonpath setting; no test manipulates
sys.path.
"""

from types import SimpleNamespace

import pytest

from sap_cluster_checks.access.sosreport_discovery import SOSReportDiscoveryMixin
from sap_cluster_checks.access.ssh_discovery import SSHDiscoveryMixin


@pytest.fixture
def sos_mock_host():
    """Factory: a host for SOSReportDiscoveryMixin tests.

    Carries a cluster-config namespace by default; extra keyword
    attributes land on the instance (fake methods, monkeypatch targets).
    """

    def _make(**attrs):
        host = SOSReportDiscoveryMixin()
        host.config = attrs.pop("config", None) or SimpleNamespace(clusters={})
        host.debug = attrs.pop("debug", False)
        for key, value in attrs.items():
            setattr(host, key, value)
        return host

    return _make


@pytest.fixture
def ssh_mock_host():
    """Factory: a host for SSHDiscoveryMixin tests.

    Same contract as sos_mock_host, plus self.SSH_TIMEOUT preset.
    """

    def _make(**attrs):
        host = SSHDiscoveryMixin()
        host.config = attrs.pop("config", None) or SimpleNamespace(clusters={})
        host.debug = attrs.pop("debug", False)
        host.SSH_TIMEOUT = attrs.pop("ssh_timeout", 3)
        for key, value in attrs.items():
            setattr(host, key, value)
        return host

    return _make
