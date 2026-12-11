"""P3 (Review Round 2): get_cluster_resources_config re-runs 6-7 pcs
subprocesses on every call (~25 per run; worse: the hana_nodes_only
rule path calls it per rule). One run parses ONE cib - the result is
cached on the engine and invalidated by reset_run_state (C14 wiring)
and by the access-config refresh (rerun with new sosreports).

Failures stay uncached: an unavailable cib today may be available
later (same reasoning as the C17 _run_pcs cache).
"""

from sap_cluster_checks.rules.engine import RulesEngine


class _CountingParser:
    """Stand-in for CIBParser counting get_report_summary() calls."""

    calls = 0
    sos_dirs = []

    @classmethod
    def from_sosreport(cls, sos_path):
        if not any(str(d).startswith(str(sos_path)) for d in cls.sos_dirs):
            return None
        return cls

    @classmethod
    def from_live_system(cls):
        return None

    @classmethod
    def is_available(cls):
        return True

    @classmethod
    def get_report_summary(cls):
        cls.calls += 1
        return {"available": True, "sap_hana": {"cln_SAPHanaCon_HDB00": {"SID": "S4D"}}}


def _engine_with_sosreport(tmp_path, monkeypatch):
    # patch the name the ENGINE actually calls: 'from ..lib import
    # CIBParser' binds its own reference at import time
    import sap_cluster_checks.rules.engine as engine_mod

    sos = tmp_path / "sosreport-node1-12345678-x"
    (sos / "etc").mkdir(parents=True)
    _CountingParser.sos_dirs = [sos]
    _CountingParser.calls = 0

    monkeypatch.setattr(engine_mod, "CIBParser", _CountingParser)

    return RulesEngine(
        access_config={
            "sosreport_directory": str(tmp_path),
            "nodes": {"node1": {"preferred_method": "sosreport", "sosreport_path": str(sos)}},
        }
    )


class TestResourceConfigCaching:
    def test_second_call_hits_the_cache(self, tmp_path, monkeypatch):
        engine = _engine_with_sosreport(tmp_path, monkeypatch)

        first = engine.get_cluster_resources_config()
        second = engine.get_cluster_resources_config()

        assert _CountingParser.calls == 1, (
            "one run parses one cib - the second call must hit the "
            "engine cache instead of re-running 6-7 pcs subprocesses"
        )
        assert first == second
        assert first["available"] is True

    def test_reset_run_state_invalidates(self, tmp_path, monkeypatch):
        engine = _engine_with_sosreport(tmp_path, monkeypatch)
        engine.get_cluster_resources_config()
        engine.reset_run_state()  # rerun boundary (C14)
        engine.get_cluster_resources_config()
        assert _CountingParser.calls == 2, "a fresh run parses afresh"

    def test_failed_lookup_is_not_cached(self, tmp_path, monkeypatch):
        # negative: unavailable cib stays uncached - it may become
        # available later in the same run (extraction, path changes)
        import sap_cluster_checks.rules.engine as engine_mod

        class _EmptyParser:
            @classmethod
            def from_sosreport(cls, sos_path):
                return None

            @classmethod
            def from_live_system(cls):
                return None

        monkeypatch.setattr(engine_mod, "CIBParser", _EmptyParser)
        sos = tmp_path / "sosreport-x"
        sos.mkdir()
        engine = RulesEngine(
            access_config={
                "sosreport_directory": str(tmp_path),
                "nodes": {"node1": {"preferred_method": "sosreport", "sosreport_path": str(sos)}},
            }
        )
        first = engine.get_cluster_resources_config()
        second = engine.get_cluster_resources_config()
        assert first == {"available": False}
        assert second == {"available": False}
