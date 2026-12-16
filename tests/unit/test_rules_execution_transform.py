"""Tests for RulesEngine._transform_pcs_for_cib()."""

from sap_cluster_checks.rules.engine import RulesEngine

# Module under review (test map: tests/unit/test_rules_module_map.py)
MODULE_UNDER_TEST = "sap_cluster_checks.rules.execution"


def _transform(cmd):
    """Helper: call _transform_pcs_for_cib on a fresh engine."""
    engine = RulesEngine()
    return engine._transform_pcs_for_cib(cmd)


class TestTransformPcsForCib:
    def test_pcs_property(self):
        result = _transform("pcs property config")
        assert result is not None
        assert f"-f {RulesEngine.CIB_PATH}" in result
        assert "property" in result

    def test_pcs_resource_config(self):
        result = _transform("pcs resource config")
        assert result is not None
        assert f"-f {RulesEngine.CIB_PATH}" in result
        assert "resource" in result

    def test_pcs_stonith_config(self):
        result = _transform("pcs stonith config")
        assert result is not None
        assert f"-f {RulesEngine.CIB_PATH}" in result
        assert "stonith" in result

    def test_pcs_constraint(self):
        result = _transform("pcs constraint")
        assert result is not None
        assert f"-f {RulesEngine.CIB_PATH}" in result
        assert "constraint" in result

    def test_non_pcs_command_returns_none(self):
        result = _transform("systemctl status pacemaker")
        assert result is None

    def test_pcs_status_returns_none(self):
        result = _transform("pcs status")
        assert result is None

    def test_pcs_cluster_returns_none(self):
        result = _transform("pcs cluster status")
        assert result is None

    def test_transformed_command_format(self):
        result = _transform("pcs resource config")
        expected = f"pcs -f {RulesEngine.CIB_PATH} resource config"
        assert result == expected


class TestExecuteCommandCibFallback:
    """The transform is wired into _execute_command: a stopped cluster
    with a cib.xml on disk answers pcs queries from the file."""

    def test_pcs_query_uses_cib_when_cluster_stopped(self, monkeypatch):
        engine = RulesEngine()
        monkeypatch.setattr(engine, "_check_cluster_status", lambda *a, **kw: (False, True))
        captured = {}

        def fake_raw(cmd, node=None, method="ssh", user=None, timeout=None):
            captured["cmd"] = cmd
            return True, "resource config from cib"

        monkeypatch.setattr(engine, "_execute_command_raw", fake_raw)

        ok, out = engine._execute_command("pcs resource config", "node1", "ssh")

        assert ok
        assert out == "resource config from cib"
        assert f"-f {RulesEngine.CIB_PATH}" in captured["cmd"], (
            "cluster stopped + cib available: the query must run against cib.xml"
        )

    def test_cluster_running_keeps_original_command(self, monkeypatch):
        engine = RulesEngine()
        monkeypatch.setattr(engine, "_check_cluster_status", lambda *a, **kw: (True, True))
        captured = {}

        def fake_raw(cmd, node=None, method="ssh", user=None, timeout=None):
            captured["cmd"] = cmd
            return True, "live"

        monkeypatch.setattr(engine, "_execute_command_raw", fake_raw)

        ok, out = engine._execute_command("pcs resource config", "node1", "ssh")

        assert ok
        assert captured["cmd"] == "pcs resource config"

    def test_non_pcs_command_never_probes_cluster_state(self, monkeypatch):
        engine = RulesEngine()

        def boom(*a, **kw):
            raise AssertionError("crm_mon queries must not run for non-pcs commands")

        monkeypatch.setattr(engine, "_check_cluster_status", boom)

        def fake_raw(cmd, node=None, method="ssh", user=None, timeout=None):
            return True, "ok"

        monkeypatch.setattr(engine, "_execute_command_raw", fake_raw)
        ok, _ = engine._execute_command("crm_mon -1", "node1", "ssh")
        assert ok


class TestF9MultiPcsPipelines:
    """F9 (external audit 2026-12-16): the transform replaced only the
    FIRST matching pcs subcommand. A pipeline like 'pcs property ...;
    pcs status ...; pcs stonith config' rewrote only 'pcs property' -
    'pcs stonith config' hit the stopped stack, printed nothing and
    produced a false FAILED 'No STONITH/fencing resources configured'
    exactly when the cluster is down."""

    def test_every_matching_subcommand_is_transformed(self):
        result = _transform("pcs property list; pcs status resources; pcs stonith config")
        assert result is not None
        assert result.count(f"-f {RulesEngine.CIB_PATH}") == 2, (
            "both transformable subcommands must be rewritten"
        )
        assert f"pcs -f {RulesEngine.CIB_PATH} property list" in result
        assert f"pcs -f {RulesEngine.CIB_PATH} stonith config" in result

    def test_unsupported_subcommand_stays_untouched(self):
        result = _transform("pcs property list; pcs status resources")
        assert result is not None
        assert "pcs status" in result, "pcs status cannot run against a file and stays as-is"

    def test_single_command_still_works(self):
        result = _transform("pcs stonith config")
        assert result == f"pcs -f {RulesEngine.CIB_PATH} stonith config"

    def test_repeated_subcommand_all_replaced(self):
        result = _transform("pcs property X | grep a; pcs property Y | grep b")
        assert result is not None
        assert result.count(f"-f {RulesEngine.CIB_PATH}") == 2
