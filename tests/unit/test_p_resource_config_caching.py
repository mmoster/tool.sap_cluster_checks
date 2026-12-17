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


class TestF13LiveCibFallbackOnlyForLocalNodes:
    """F-13 (re-review 2026-12-17): get_cluster_resources_config fell
    back to CIBParser.from_live_system() unconditionally - in SSH mode
    that parses the WORKSTATION's own cib.xml as the cluster's CIB
    (wrong-host data feeding report and rules). The fallback runs only
    when a discovered node is local."""

    def test_ssh_only_never_reads_the_workstation_cib(self, monkeypatch):
        import sap_cluster_checks.rules.engine as engine_mod

        class _NoLocalFallback:
            @classmethod
            def from_live_system(cls):
                raise AssertionError("the workstation's cib must not be read when no node is local")

        monkeypatch.setattr(engine_mod, "CIBParser", _NoLocalFallback)
        engine = RulesEngine(access_config={"nodes": {"hana-03": {"preferred_method": "ssh"}}})
        assert engine.get_cluster_resources_config() == {"available": False}

    def test_sosreport_only_never_reads_the_workstation_cib(self, tmp_path, monkeypatch):
        import sap_cluster_checks.rules.engine as engine_mod

        sos = tmp_path / "sosreport-x"
        sos.mkdir()

        class _NoLocalFallback:
            @classmethod
            def from_sosreport(cls, sos_path):
                return None

            @classmethod
            def from_live_system(cls):
                raise AssertionError("the workstation's cib must not be read when no node is local")

        monkeypatch.setattr(engine_mod, "CIBParser", _NoLocalFallback)
        engine = RulesEngine(
            access_config={
                "nodes": {"hana-03": {"preferred_method": "sosreport", "sosreport_path": str(sos)}}
            }
        )
        assert engine.get_cluster_resources_config() == {"available": False}

    def test_local_node_still_uses_the_live_cib(self, monkeypatch):
        import sap_cluster_checks.rules.engine as engine_mod

        class _LiveParser:
            @classmethod
            def from_live_system(cls):
                return cls

            @classmethod
            def is_available(cls):
                return True

            @classmethod
            def get_report_summary(cls):
                return {"available": True, "source": "live"}

        monkeypatch.setattr(engine_mod, "CIBParser", _LiveParser)
        engine = RulesEngine(access_config={"nodes": {"hana-03": {"preferred_method": "local"}}})
        assert engine.get_cluster_resources_config() == {"available": True, "source": "live"}
