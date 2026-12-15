"""Node -> sosreport-directory resolution (C7/A3, Review Round 2).

Three copies of the same 'find the sosreport dir for this node' scan
lived in RulesEngine (_run_sos_cmd, _read_sosreport,
_resolve_node_sosreport_dir) and all matched by bare substring:
`node in item.name` resolved node 'hana1' to 'sosreport-hana10-...'
(any neighbor whose hostname merely contains the node name), silently
reading the wrong node's data with no error.

The shared helper resolves by token boundary instead: the node name
must appear delimited (dash/underscore/dot or string start/end), and
several captures for the same node resolve deterministically to the
newest one. Fixture shapes mirror the collection naming convention
'sosreport-<hostname>-<cluster>-<date>-<random>' from real sosreports.
"""

import pytest

from sap_cluster_checks.rules.engine import RulesEngine

# Module under review (test map: tests/unit/test_rules_module_map.py)
MODULE_UNDER_TEST = "sap_cluster_checks.rules.sosreport"


def _make_sos_dir(base, name, marker):
    """Create a sosreport dir under base containing an id marker file."""
    d = base / name / "etc"
    d.mkdir(parents=True)
    (d / "marker.txt").write_text(marker)
    return base / name


@pytest.fixture
def engine():
    return RulesEngine()


class TestReadSosreportNodeMatching:
    def test_shorter_node_name_does_not_read_longer_hosts_report(self, engine, tmp_path):
        """'hana1' must not resolve 'sosreport-hana10-...': reading data
        for the wrong node exactly like real clusters hit when hana1 and
        hana10 coexist."""
        _make_sos_dir(tmp_path, "sosreport-hana10-prod-2026-12-11-abcdef", "HANA10-DATA")

        ok, output = engine._read_sosreport("etc/marker.txt", "hana1", str(tmp_path))
        assert ok is False, (
            "substring matching resolved node 'hana1' to the hana10 "
            "sosreport - a token-boundary check must reject it"
        )

    def test_node_token_boundary_matches_own_report(self, engine, tmp_path):
        _make_sos_dir(tmp_path, "sosreport-hana10-prod-2026-12-11-abcdef", "HANA10-DATA")
        _make_sos_dir(tmp_path, "sosreport-hana1-prod-2026-12-11-zzzzzz", "HANA1-DATA")

        ok, output = engine._read_sosreport("etc/marker.txt", "hana1", str(tmp_path))
        assert ok is True
        assert output.strip() == "HANA1-DATA", "must read node hana1's own report"

    def test_node_name_must_be_delimited(self, engine, tmp_path):
        # embedded without separators: not this node's report
        _make_sos_dir(tmp_path, "sosreport-xhana1x-prod-2026-12-11-abcdef", "WRONG")

        ok, output = engine._read_sosreport("etc/marker.txt", "hana1", str(tmp_path))
        assert ok is False

    def test_newest_capture_wins_for_same_node(self, engine, tmp_path):
        """Two captures of the same node: deterministic newest-by-name
        (iterdir order is filesystem-dependent and could pick the stale
        report silently)."""
        _make_sos_dir(tmp_path, "sosreport-hana1-prod-2026-12-09-oldone", "OLD")
        _make_sos_dir(tmp_path, "sosreport-hana1-prod-2026-12-11-newone", "NEW")

        ok, output = engine._read_sosreport("etc/marker.txt", "hana1", str(tmp_path))
        assert ok is True
        assert output.strip() == "NEW"

    def test_direct_sos_base_still_used(self, engine, tmp_path):
        # sos_base IS the sosreport itself (single-report mode)
        _make_sos_dir(tmp_path, "sosreport-clu1", "DIRECT")
        ok, output = engine._read_sosreport(
            "etc/marker.txt", "node9", str(tmp_path / "sosreport-clu1")
        )
        assert ok is True
        assert output.strip() == "DIRECT"


class TestRunSosCmdNodeMatching:
    def test_run_sos_cmd_uses_token_boundary(self, engine, tmp_path):
        _make_sos_dir(tmp_path, "sosreport-hana10-prod-2026-12-11-abcdef", "HANA10-DATA")
        _make_sos_dir(tmp_path, "sosreport-hana1-prod-2026-12-11-zzzzzz", "HANA1-DATA")

        ok, output = engine._run_sos_cmd("cat {file}", "etc/marker.txt", "hana1", str(tmp_path))
        assert ok is True
        assert output.strip() == "HANA1-DATA", (
            "_run_sos_cmd shares the resolution logic and must not read "
            "another node's sosreport either"
        )


class TestResolveNodeSosreportDirMatching:
    def test_no_substring_hit_through_access_config(self, tmp_path):
        """_resolve_node_sosreport_dir (used by hadr reconstruction)
        must not resolve via bare substring either."""
        _make_sos_dir(tmp_path, "sosreport-hana10-prod-2026-12-11-abcdef", "HANA10-DATA")
        engine = RulesEngine(
            access_config={
                "sosreport_directory": str(tmp_path),
                "nodes": {"hana1": {"preferred_method": "sosreport"}},
            }
        )
        assert engine._resolve_node_sosreport_dir("hana1") is None

    def test_resolves_own_node_dir(self, tmp_path):
        _make_sos_dir(tmp_path, "sosreport-hana1-prod-2026-12-11-zzzzzz", "HANA1-DATA")
        _make_sos_dir(tmp_path, "sosreport-hana10-prod-2026-12-11-abcdef", "HANA10-DATA")
        engine = RulesEngine(
            access_config={
                "sosreport_directory": str(tmp_path),
                "nodes": {"hana1": {"preferred_method": "sosreport"}},
            }
        )
        resolved = engine._resolve_node_sosreport_dir("hana1")
        assert resolved is not None
        assert resolved.name == "sosreport-hana1-prod-2026-12-11-zzzzzz"
