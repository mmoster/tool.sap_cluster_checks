"""Phantom-node fix: sosreport directory names split badly for hostnames
containing hyphens. 'sosreport-hana-03-12345667890-...' split on '-'
yielded 'hana' as the node name - a phantom third node in every report
of a two-node cluster (user finding, 2026-12-03). /etc/hostname inside
the archive is authoritative; the filename is only a fallback (node
name = segment between 'sosreport-' and the numeric case ID).
"""

import os
from types import SimpleNamespace

from tool.sap_cluster_checks.access.sosreport_discovery import (
    SOSReportDiscoveryMixin,
)


class _Discovery(SOSReportDiscoveryMixin):
    """Minimal host carrying the mixin (needs only sosreport_dir)."""

    def __init__(self, sosreport_dir):
        self.sosreport_dir = sosreport_dir
        self.config = SimpleNamespace()


def _make_sosreport(base, dirname, hostname=None):
    d = base / dirname
    (d / "etc").mkdir(parents=True)
    if hostname is not None:
        (d / "etc" / "hostname").write_text(hostname + "\n")
    return d


def test_hyphenated_hostname_resolved_via_etc_hostname(tmp_path, capsys):
    """Two archives of hana-03/hana-04 must map to exactly those nodes."""
    _make_sosreport(tmp_path, "sosreport-hana-03-12345667890-2026-11-26-abc", "hana-03")
    _make_sosreport(tmp_path, "sosreport-hana-04-12345667890-2026-11-26-xyz", "hana-04")

    found = _Discovery(str(tmp_path)).discover_sosreports()

    assert sorted(found.keys()) == ["hana-03", "hana-04"], (
        "the filename split must not produce a phantom 'hana' node"
    )


def test_filename_fallback_without_etc_hostname(tmp_path, capsys):
    """Without etc/hostname, the filename parse still yields the full
    hyphenated node name (segment before the numeric case ID), never
    the first hyphen fragment."""
    _make_sosreport(tmp_path, "sosreport-hana-03-12345667890-2026-11-26-abc")

    found = _Discovery(str(tmp_path)).discover_sosreports()

    assert list(found.keys()) == ["hana-03"]


def test_simple_hostname_still_works(tmp_path, capsys):
    _make_sosreport(tmp_path, "sosreport-node1-12345678-2026-11-26-abc", "node1")

    found = _Discovery(str(tmp_path)).discover_sosreports()

    assert list(found.keys()) == ["node1"]
