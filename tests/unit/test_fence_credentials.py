"""CHK_STONITH_CONFIG: literal fence credential detection (P3: rule 3/4).

Fence resource attributes are stored in the CIB - readable on every
cluster node and carried into sosreports/CIB dumps. Literal passwd=
parameters are flagged with a recommendation for credential
indirection. Real shapes: ndc's fence_kubevirt (kubeconfig=, clean)
and the classic fence_apc/fence_ipmilan ' passwd=...' attributes.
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

# Captured live from ndc1hana01 (fence_kubevirt, credential-indirected)
CLEAN_OUTPUT = """stonith-enabled=true
cluster-name=R9_Sout
---
 * R9_fence_out_kub	(stonith:fence_kubevirt):	 Started ndc1hana01
---
Resource: R9_fence_out_kub (class=stonith type=fence_kubevirt)
  Attributes: R9_fence_out_kub-instance_attributes
    kubeconfig=/root/.kube/config
    namespace=default
    pcmk_host_map=ndc1hana01:ndc1hana01-amemon
"""

# Classic shape: fence_apc with a literal password attribute
LITERAL_CREDS = """stonith-enabled=true
---
 * rsc_fence_apc	(stonith:fence_apc):	 Started
---
Resource: rsc_fence_apc (class=stonith type=fence_apc)
  Attributes: rsc_fence_apc-instance_attributes
    ip=10.0.0.5
    login=admin
    passwd=Sup3rS3cret
    pcmk_host_list=node1
"""


def _rule():
    with open(RULES_DIR / "CHK_STONITH_CONFIG.yaml") as f:
        return yaml.safe_load(f)


def _parse(output):
    return RulesEngine()._parse_output(output, _rule()["parser"])


class TestParser:
    def test_clean_kubevirt_shape_no_match(self):
        parsed = _parse(CLEAN_OUTPUT)
        assert parsed.get("fence_literal_passwd") is None

    def test_literal_passwd_detected(self):
        parsed = _parse(LITERAL_CREDS)
        assert parsed["fence_literal_passwd"] == "passwd=Sup3rS3cret"

    def test_pcmk_host_map_does_not_match(self):
        # pcmk_host_map contains colons and node names - must not trip the pattern
        parsed = _parse(CLEAN_OUTPUT)
        assert parsed.get("fence_literal_passwd") is None


class TestValidation:
    def _cred_failure(self, parsed):
        engine = RulesEngine()
        for exp in _rule()["validation_logic"]["expectations"]:
            if exp.get("key") != "fence_literal_passwd":
                continue
            passed, message, _ = engine._evaluate_expectation(parsed, exp)
            if not passed:
                return message
        return None

    def test_clean_cluster_passes(self):
        assert self._cred_failure(_parse(CLEAN_OUTPUT)) is None

    def test_literal_creds_warn_actionable(self):
        failed = self._cred_failure(_parse(LITERAL_CREDS))
        assert failed and "credential indirection" in failed
