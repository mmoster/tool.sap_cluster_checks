"""Hostname fallbacks for sos 4.x archives without etc/hostname.

Modern sosreports collected with a minimal plugin set (-o pacemaker,
corosync, saphana, ...) lack the host plugin and therefore etc/hostname.
When the run also used --label, the filename cannot separate host from
label ('sosreport-dc1hana1-hana-scaleout-cluster-2026-09-14-yzhsidv').
The crm_report collector config (REPORT_TARGET) is the authoritative
fallback in that case - found against a real RHEL 9.6 scale-out archive.
"""

from types import SimpleNamespace

from sap_cluster_checks.access.sosreport_discovery import (
    SOSReportDiscoveryMixin,
)


class _Discovery(SOSReportDiscoveryMixin):
    """Minimal host carrying the mixin (needs only sosreport_dir)."""

    def __init__(self, sosreport_dir):
        self.sosreport_dir = sosreport_dir
        self.config = SimpleNamespace()


def _make_sosreport(base, dirname):
    d = base / dirname
    (d / "etc").mkdir(parents=True)
    return d


def _add_crm_report_collector(sos_dir, target):
    crm = sos_dir / "sos_commands" / "pacemaker" / "crm_report"
    crm.mkdir(parents=True)
    (crm / "collector").write_text(
        f'REPORT_HOME="crm_report"\nREPORT_MASTER="{target}"\nREPORT_TARGET="{target}"\n'
    )


def test_sos4_label_named_archive_without_etc_hostname(tmp_path, capsys):
    """sos 4.x + --label naming: no etc/hostname, no 5-digit case ID.

    The filename regex cannot split 'dc1hana1' from the label
    'hana-scaleout-cluster'; the crm_report collector must supply the
    hostname.
    """
    d = _make_sosreport(tmp_path, "sosreport-dc1hana1-hana-scaleout-cluster-2026-09-14-yzhsidv")
    _add_crm_report_collector(d, "dc1hana1")

    found = _Discovery(str(tmp_path)).discover_sosreports()

    assert list(found.keys()) == ["dc1hana1"], (
        "sos 4.x label-named archives without etc/hostname must resolve "
        "via the crm_report collector, not the label-bearing filename"
    )


def test_collector_fqdn_is_shortened(tmp_path, capsys):
    d = _make_sosreport(tmp_path, "sosreport-node1-label-2026-09-14-abcdefg")
    _add_crm_report_collector(d, "node1.example.com")

    found = _Discovery(str(tmp_path)).discover_sosreports()

    assert list(found.keys()) == ["node1"]


def test_etc_hostname_still_wins_over_collector(tmp_path, capsys):
    d = _make_sosreport(tmp_path, "sosreport-node1-label-2026-09-14-abcdefg")
    (d / "etc" / "hostname").write_text("authoritative\n")
    _add_crm_report_collector(d, "from-collector")

    found = _Discovery(str(tmp_path)).discover_sosreports()

    assert list(found.keys()) == ["authoritative"]


def test_no_hostname_sources_means_not_discovered(tmp_path, capsys):
    """An archive with neither source must not produce a phantom node."""
    _make_sosreport(tmp_path, "sosreport-something-2026-09-14-abcdefg")

    found = _Discovery(str(tmp_path)).discover_sosreports()

    assert found == {}


def test_hostile_collector_value_is_rejected(tmp_path, caplog):
    """R-3 (re-review 2026-12-17): the collector file is remote-controlled
    archive content. An injection-shaped REPORT_TARGET (path separator,
    shell metachars, leading dash for ssh options) must not become a
    node key - it is an SSH target later."""
    d = _make_sosreport(tmp_path, "sosreport-node1-label-2026-09-14-abcdefg")
    _add_crm_report_collector(d, "host; rm -rf /")

    found = _Discovery(str(tmp_path)).discover_sosreports()

    assert found == {}, "an implausible collector hostname must yield no node"


def test_collector_with_invalid_target_falls_through_to_master(tmp_path):
    """REPORT_TARGET invalid -> the REPORT_MASTER line may still hold the
    node name; only a fully implausible pair yields nothing."""
    d = _make_sosreport(tmp_path, "sosreport-node1-label-2026-09-14-abcdefg")
    crm = d / "sos_commands" / "pacemaker" / "crm_report"
    crm.mkdir(parents=True)
    (crm / "collector").write_text('REPORT_MASTER="node1"\nREPORT_TARGET="host; rm -rf /"\n')

    found = _Discovery(str(tmp_path)).discover_sosreports()

    assert list(found.keys()) == ["node1"]
