"""S5 (Review Round 2): fence-secret ingestion filter.

The discovery-time fence parameter filter excluded only keys containing
'pass', while the executor's redaction vocabulary knows secret, token,
api_key, access_key and community (SNMP community strings - classic
fence-agent credentials). Today the remote grep pipeline happens to
fetch only a narrow key set; relying on that is no defense - if the
probe ever widens (or an agent prints more), the local filter silently
stored the secrets into the saved cluster config.
"""

from types import SimpleNamespace

from sap_cluster_checks import executor
from sap_cluster_checks.access.ssh_discovery import SSHDiscoveryMixin

# fence-agent output wider than today's remote grep - simulates a
# widened probe or an agent printing more
FENCE_PARAMS = """  ipaddr=10.0.0.5
  login=fenceuser
  passwd=SECRET
  community=public
  auth_token=abc123
  api_key=XYZ
  my_passphrase=SECRET2
  idpass=SECRET3
"""


def _host_with_fence(monkeypatch):
    class _Host(SSHDiscoveryMixin):
        def __init__(self):
            self.config = SimpleNamespace(clusters={})
            self.debug = False
            self.SSH_TIMEOUT = 3

    def fake_run_ssh(target, cmd, user="root", **kwargs):
        if "pcs stonith status" in cmd:
            return True, "  * myfence\t(stonith:fence_vmware):  Started node1\n"
        if "stonith:[a-z_]" in cmd:
            return True, "stonith:fence_vmware\n"
        if "ipaddr|login" in cmd:
            return True, FENCE_PARAMS
        return True, ""

    monkeypatch.setattr(executor, "run_ssh", fake_run_ssh)
    return _Host()


def test_fence_secret_keys_are_not_ingested(monkeypatch):
    host = _host_with_fence(monkeypatch)
    info = host.discover_hana_info("node1")

    params = info.get("stonith_params", {})
    assert "passwd" not in params, "pass-filtered keys stay out"
    assert "community" not in params, (
        "SNMP community strings are fence credentials (the executor's "
        "redaction knows this; the ingestion filter only checked 'pass')"
    )
    assert "auth_token" not in params
    assert "api_key" not in params
    assert "my_passphrase" not in params, (
        "security-review catch: the vocabulary fullmatch alone "
        "regressed against the old 'pass'-substring filter - keys "
        "like my_passphrase/idpass went from excluded to ingested. "
        "The filter is the UNION of both checks, never the intersection"
    )
    assert "idpass" not in params
    # non-secret parameters still flow
    assert params.get("ipaddr") == "10.0.0.5"
    assert params.get("login") == "fenceuser"


def test_is_secret_key_matches_executor_vocabulary():
    # THE one shared vocabulary: ingestion filter and redaction must
    # agree on what a secret is
    for key in (
        "passwd",
        "passwd_script",
        "community",
        "auth_token",
        "api_key",
        "access_key",
        "SECRET",
    ):
        assert executor.is_secret_key(key), f"{key} must count as a secret key"
    for key in ("ipaddr", "login", "ssl", "pcmk_host_map", "port", "ip"):
        assert not executor.is_secret_key(key), f"{key} is not a secret"


class TestStonithTypeDiscovery:
    """C19 (Review Round 2): the stonith-type probe grepped for the
    legacy 'stonith:' token only - modern pcs prints
    '(class=stonith type=fence_xvm)' and the probe came up empty, so
    stonith_type silently disappeared from discovered configs."""

    def _host_with_stonith_output(self, monkeypatch, stonith_config_output):
        class _Host(SSHDiscoveryMixin):
            def __init__(self):
                self.config = SimpleNamespace(clusters={})
                self.debug = False
                self.SSH_TIMEOUT = 3

        def fake_run_ssh(target, cmd, user="root", **kwargs):
            if "pcs stonith status" in cmd:
                return True, "  * myfence\t(stonith:fence_xvm):  Started node1\n"
            if "pcs stonith config" in cmd and "grep" in cmd:
                # simulate the remote pipeline: apply the shipped grep
                import re as _re

                m = _re.search(r"stonith:[a-z_]+|type=[a-zA-Z0-9_/.-]+", stonith_config_output)
                return True, (m.group(0) + "\n") if m else ""
            if "pcs stonith config" in cmd:
                return True, stonith_config_output
            return True, ""

        monkeypatch.setattr(executor, "run_ssh", fake_run_ssh)
        return _Host()

    def test_modern_pcs_type_extracted(self, monkeypatch):
        host = self._host_with_stonith_output(
            monkeypatch,
            "Resource: myfence (class=stonith type=fence_xvm)\n"
            "  Attributes: myfence-instance_attributes\n"
            "    ipport=1229\n"
            "  Operations:\n"
            "    monitor: myfence-monitor-interval-60s\n",
        )
        info = host.discover_hana_info("node1")
        assert info.get("stonith_type") == "fence_xvm", (
            "modern pcs (RHEL 9/10, pcs 0.11+) prints class=/type= - the "
            "legacy 'stonith:' grep found nothing here"
        )

    def test_legacy_output_still_extracted(self, monkeypatch):
        host = self._host_with_stonith_output(
            monkeypatch,
            " stonith-myfence (stonith:fence_ipmilan): \n",
        )
        info = host.discover_hana_info("node1")
        assert info.get("stonith_type"), "legacy output keeps working"
