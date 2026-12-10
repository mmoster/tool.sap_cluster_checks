"""CHK_COROSYNC_CRYPTO: parser pins against real captured shapes and
validation through the engine.

Shapes from a real sosreport (corosync-cmapctl / corosync.conf) and
the live cmapctl output; the authkey stat forms mirror 'stat -c'.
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


def _rule():
    with open(RULES_DIR / "CHK_COROSYNC_CRYPTO.yaml") as f:
        return yaml.safe_load(f)


def _parse(output):
    return RulesEngine()._parse_output(output, _rule()["parser"])


LIVE_CMAPCTL = """=== TOTEM_CRYPTO ===
totem.crypto_cipher (str) = aes256
totem.crypto_hash (str) = sha256
=== AUTHKEY ===
authkey mode=400 owner=root size=256
"""

SOS_CONF_GREP = """=== TOTEM_CRYPTO ===
crypto_cipher: aes256
crypto_hash: sha256
=== AUTHKEY ===
authkey mode=400 owner=root size=256
"""

NO_CRYPTO = """=== TOTEM_CRYPTO ===
no_crypto_config
=== AUTHKEY ===
authkey mode=644 owner=hacluster size=128
"""


class TestParser:
    def test_live_cmapctl_shape(self):
        parsed = _parse(LIVE_CMAPCTL)
        assert parsed["crypto_cipher"] == "aes256"
        assert parsed["crypto_hash"] == "sha256"
        assert parsed["authkey_mode"] == "400"

    def test_sos_conf_grep_shape(self):
        parsed = _parse(SOS_CONF_GREP)
        assert parsed["crypto_cipher"] == "aes256"
        assert parsed["authkey_mode"] == "400"

    def test_missing_crypto_marker(self):
        parsed = _parse(NO_CRYPTO)
        assert parsed["no_crypto_config"] == "no_crypto_config"
        assert parsed["authkey_mode"] == "644"

    def test_missing_authkey_marker(self):
        parsed = _parse("=== TOTEM_CRYPTO ===\nno_crypto_config\n=== AUTHKEY ===\nno_authkey")
        assert parsed["no_authkey"] == "no_authkey"


class TestValidation:
    def run_against(self, output):
        """Mirror the engine's expectation loop (match_mode: all)."""
        rule = _rule()
        parsed = _parse(output)
        engine = RulesEngine()
        failed, pass_msgs = [], []
        for exp in rule["validation_logic"]["expectations"]:
            passed, message, pass_msg = engine._evaluate_expectation(parsed, exp)
            if passed:
                if pass_msg:
                    pass_msgs.append(pass_msg)
            else:
                failed.append(message)
        return failed, pass_msgs

    def test_hardened_cluster_passes(self):
        failed, pass_msgs = self.run_against(LIVE_CMAPCTL)
        assert failed == [], failed
        assert any("crypto cipher: aes256" in m for m in pass_msgs)

    def test_no_crypto_fails(self):
        failed, _ = self.run_against(NO_CRYPTO)
        assert any("unencrypted" in m for m in failed)

    def test_open_authkey_perms_fail(self):
        failed, _ = self.run_against(NO_CRYPTO)
        assert any("authkey" in m and "644" in m for m in failed)
