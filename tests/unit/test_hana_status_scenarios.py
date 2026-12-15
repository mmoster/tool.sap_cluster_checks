"""Scenario tests for the HANA status mixin (HanaStatusMixin).

test_hana_sr_topology.py pins the pure parser; these tests drive the
GATHER paths: the managed/unmanaged decision, the topology query edge
cases, the offline global.ini merge logic, and the four-step
sr_stateConfiguration fallback chain used when the DB is down.
"""

from types import SimpleNamespace

from sap_cluster_checks.lib.hana_status import HanaStatusMixin
from sap_cluster_checks.rules.engine import CheckStatus


class _Engine:
    """Fake rules engine: returns the first response whose needle
    appears in the command, else (False, '')."""

    def __init__(self, responses=None):
        self.responses = responses or []
        self.commands = []

    def _execute_command_raw(self, cmd, node, method, user=None):
        self.commands.append((cmd, node, method, user))
        for needle, result in self.responses:
            if needle in cmd:
                return result
        return (False, "")


class _Host(HanaStatusMixin):
    def __init__(self, engine=None, resource_state="running", access_config=None):
        self.rules_engine = engine or _Engine()
        self._hana_resource_state = resource_state
        self._hana_db_status = {}
        self._debug_print = lambda *a, **k: None
        self.access_config = access_config
        self.check_results = []


class _InstallResult:
    """Minimal shape of an install-check result consumed by the mixin."""

    def __init__(self, node, parsed, status=CheckStatus.PASSED):
        self.status = status
        self.node = node
        self.details = {"parsed": parsed}


HANA_NODES = {"node1": {"preferred_method": "ssh"}}


class TestManagedDecision:
    def test_cluster_down_flag_disables_hana_managed(self, capsys):
        # cluster_running=False in the access config beats a running
        # resource: HANA cannot be cluster-managed when the cluster is down
        access = SimpleNamespace(clusters={"clu1": {"cluster_running": False}})
        host = _Host(resource_state="running", access_config=access)

        host._gather_hana_db_status([], {})

        assert host._hana_db_status["db_running"] is False
        assert host._hana_db_status["hana_managed"] is False
        out = capsys.readouterr().out
        assert "HANA is NOT managed by the cluster" in out

    def test_stopped_db_reports_not_running(self, capsys):
        host = _Host(resource_state="stopped")
        install = [
            _InstallResult(
                "node1", {"sidadm": "s4dadm", "hana_installed": "HANA_INSTALLED", "sid": "S4D"}
            )
        ]

        host._gather_hana_db_status(install, HANA_NODES)

        assert host._hana_db_status["db_running"] is False
        assert host._hana_db_status["stopped_nodes"] == ["node1"]
        assert "HANA database NOT running on any node" in capsys.readouterr().out


class TestTopologyQueryEdges:
    def test_invalid_sidadm_user_is_skipped(self):
        # 'Bad-User' must never reach su - (command injection surface)
        engine = _Engine()
        host = _Host(engine=engine, resource_state="stopped")
        install = [
            _InstallResult("node1", {"sidadm": "Bad-User", "hana_running": "yes", "sid": "S4D"})
        ]

        host._gather_hana_db_status(install, HANA_NODES)

        assert engine.commands == [], "no command may run for an invalid sidadm"
        assert "sr_topology" not in host._hana_db_status

    def test_unparseable_sr_state_output_still_records_source(self):
        # hdbnsutil answered, but the output has no sites: the source is
        # kept (sr_info), topology is not fabricated
        engine = _Engine([("hdbnsutil", (True, "totally unrelated output"))])
        host = _Host(engine=engine, resource_state="stopped")
        install = [
            _InstallResult("node1", {"sidadm": "s4dadm", "hana_running": "yes", "sid": "S4D"})
        ]

        host._gather_hana_db_status(install, HANA_NODES)

        assert host._hana_db_status["sr_source"] == "hdbnsutil -sr_state (direct query)"
        assert host._hana_db_status["sr_info"] == "totally unrelated output"
        assert "sr_topology" not in host._hana_db_status

    def test_failed_hdbnsutil_query_leaves_topology_unset(self):
        # hdbnsutil did not answer at all: no source, no topology, and
        # the flow continues to the maintenance result
        host = _Host(engine=_Engine(), resource_state="stopped")
        install = [
            _InstallResult("node1", {"sidadm": "s4dadm", "hana_running": "yes", "sid": "S4D"})
        ]

        host._gather_hana_db_status(install, HANA_NODES)

        assert host._hana_db_status["sr_source"] == "hdbnsutil -sr_state (direct query)"
        assert host._hana_db_status["sr_info"] in (None, "")
        assert "sr_topology" not in host._hana_db_status


class TestOfflineGlobalIniTopology:
    def test_no_sidadm_is_a_noop(self):
        host = _Host()
        host._query_sr_topology_offline({"node1": {"preferred_method": "ssh"}}, sidadm=None)
        assert "sr_topology" not in host._hana_db_status

    def test_same_site_on_two_nodes_merges_into_one(self):
        ini = "site_name=DC1\nmode=primary\nsite_id=1\n"
        engine = _Engine([("global.ini", (True, ini))])
        host = _Host(engine=engine)

        host._query_sr_topology_offline(
            {"n1": {"preferred_method": "ssh"}, "n2": {"preferred_method": "ssh"}},
            sidadm="s4dadm",
        )

        sites = host._hana_db_status["sr_topology"]["sites"]
        assert len(sites) == 1, "two nodes of one site are ONE site"
        assert set(sites[0]["hosts"]) == {"n1", "n2"}

    def test_site_without_mode_is_unknown_then_upgraded(self):
        # first node's global.ini has no mode line (unknown role); the
        # second node carries mode=primary for the same site - the
        # stronger signal must win
        class _TwoNodeEngine:
            def _execute_command_raw(self, cmd, node, method, user=None):
                if node == "n1":
                    return True, "site_name=DC1\n"
                return True, "site_name=DC1\nmode=primary\n"

        host = _Host(engine=_TwoNodeEngine())
        host._query_sr_topology_offline(
            {"n1": {"preferred_method": "ssh"}, "n2": {"preferred_method": "ssh"}},
            sidadm="s4dadm",
        )
        sites = host._hana_db_status["sr_topology"]["sites"]
        assert len(sites) == 1
        assert sites[0]["role"] == "primary"


class TestSrStateConfigurationChain:
    """DB down: the four-step fallback chain for the last known SR config."""

    def _stopped_install(self):
        return [
            _InstallResult(
                "node1", {"sidadm": "s4dadm", "hana_installed": "HANA_INSTALLED", "sid": "S4D"}
            )
        ]

    def test_hdbnsutil_sr_state_configuration_first(self, capsys):
        engine = _Engine([("hdbnsutil -sr_stateConfiguration", (True, "last known config"))])
        host = _Host(engine=engine, resource_state="stopped")

        host._gather_hana_db_status(self._stopped_install(), HANA_NODES)

        assert host._hana_db_status["sr_source"] == "hdbnsutil -sr_stateConfiguration"
        assert host._hana_db_status["sr_info"] == "last known config"
        assert "SR configuration retrieved via hdbnsutil" in capsys.readouterr().out

    def test_saphanasr_state_configuration_second(self, capsys):
        # hdbnsutil answered "command not found" - rejected, ANGI tool next
        engine = _Engine(
            [
                ("hdbnsutil -sr_stateConfiguration", (True, "hdbnsutil: command not found")),
                ("SAPHanaSR-stateConfiguration", (True, "CIB attributes")),
            ]
        )
        host = _Host(engine=engine, resource_state="stopped")

        host._gather_hana_db_status(self._stopped_install(), HANA_NODES)

        assert host._hana_db_status["sr_source"] == "SAPHanaSR-stateConfiguration (CIB attributes)"
        assert "retrieved from CIB" in capsys.readouterr().out

    def test_saphanasr_showattr_third(self, capsys):
        engine = _Engine([("SAPHanaSR-showAttr", (True, "CIB attributes"))])
        host = _Host(engine=engine, resource_state="stopped")

        host._gather_hana_db_status(self._stopped_install(), HANA_NODES)

        assert host._hana_db_status["sr_source"] == "SAPHanaSR-showAttr (CIB attributes)"
        assert "SR attributes retrieved from CIB" in capsys.readouterr().out

    def test_crm_mon_legacy_fallback_fourth(self, capsys):
        engine = _Engine([("crm_mon -A1", (True, "hana-sr attributes"))])
        host = _Host(engine=engine, resource_state="stopped")

        host._gather_hana_db_status(self._stopped_install(), HANA_NODES)

        assert host._hana_db_status["sr_source"] == "crm_mon -A1 (CIB node attributes)"
        assert "retrieved from CIB node attributes" in capsys.readouterr().out

    def test_all_four_fail_leaves_source_unset(self):
        host = _Host(engine=_Engine(), resource_state="stopped")

        host._gather_hana_db_status(self._stopped_install(), HANA_NODES)

        assert host._hana_db_status["sr_source"] is None
        assert host._hana_db_status["sr_info"] is None

    def test_node_without_method_is_skipped(self):
        host = _Host(engine=_Engine(), resource_state="stopped")

        host._query_sr_state_configuration({"node1": {"preferred_method": None}}, "s4dadm")

        assert host._hana_db_status.get("sr_source") is None
        assert host.rules_engine.commands == []
