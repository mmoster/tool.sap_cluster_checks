"""CHK_TIME_SYNC: parser pins and validation (P3: rule 4/4).

Captured live shape from ndc (chronyd active, stratum 2, leap status
Normal). Failure shapes: chronyd stopped, chronyc free-running.
"""

from pathlib import Path

import yaml

from tool.sap_cluster_checks.rules.engine import RulesEngine

RULES_DIR = (
    Path(__file__).resolve().parent.parent.parent
    / "tool"
    / "sap_cluster_checks"
    / "rules"
    / "health_checks"
)

LIVE_SYNCED = """=== CHRONYD ===
active
=== TRACKING ===
Stratum         : 2
System time     : 0.000004608 seconds slow of NTP time
Leap status     : Normal
"""

CHRONYD_STOPPED = """=== CHRONYD ===
inactive
=== TRACKING ===
no_tracking
"""

NOT_SYNCED = """=== CHRONYD ===
active
=== TRACKING ===
Stratum         : 0
Leap status     : Not synchronised
"""

SOS_TRACKING_ONLY = """Stratum         : 2
System time     : 0.000004608 seconds slow of NTP time
Leap status     : Normal
"""


def _rule():
    with open(RULES_DIR / "CHK_TIME_SYNC.yaml") as f:
        return yaml.safe_load(f)


def _parse(output):
    return RulesEngine()._parse_output(output, _rule()["parser"])


def _failures(parsed):
    engine = RulesEngine()
    out = []
    for exp in _rule()["validation_logic"]["expectations"]:
        passed, message, _ = engine._evaluate_expectation(parsed, exp)
        if not passed:
            out.append(message)
    return out


class TestParser:
    def test_live_synced_shape(self):
        parsed = _parse(LIVE_SYNCED)
        assert parsed["chronyd_active"] == "active"
        assert parsed["stratum"] == "2"
        assert parsed["leap_status"] == "Normal"
        assert "seconds slow of NTP time" in parsed["system_time"]

    def test_chronyd_stopped_marker(self):
        parsed = _parse(CHRONYD_STOPPED)
        assert parsed["chronyd_inactive"] == "no_tracking" or parsed["chronyd_inactive"]


class TestValidation:
    def test_synced_passes(self):
        assert _failures(_parse(LIVE_SYNCED)) == []

    def test_sos_tracking_only_passes(self):
        # no systemd line in the archive: only the tracking verdict counts
        assert _failures(_parse(SOS_TRACKING_ONLY)) == []

    def test_chronyd_stopped_fails(self):
        failed = _failures(_parse(CHRONYD_STOPPED))
        assert failed and "clock drift" in failed[0]

    def test_not_synchronised_fails(self):
        failed = _failures(_parse(NOT_SYNCED))
        assert any("abnormal" in m for m in failed)
