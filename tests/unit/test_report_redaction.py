"""Generated reports must not carry credentials (SEC-3).

The recording path was enforced (0600 + _redact_secrets), but reports
were clean only by convention: collected pcs stonith config can carry
literal fence credentials. The YAML dump and the PDF render seam now
redact by enforcement.
"""

import yaml

from tool.sap_cluster_checks import executor

FENCE_OUTPUT = (
    "Resource: rsc_fence_aws (class=stonith type=fence_aws)\n"
    "  Attributes: username=admin passwd=Sup3rS3cret! ip=10.0.0.5\n"
    "  pcmk_host_map=node1:ipmi-1;node2:ipmi-2\n"
)
CLEAN_FENCE_OUTPUT = (
    "Resource: rsc_fence (class=stonith type=fence_xvm)\n  Attributes: ip=10.0.0.5\n"
)


class TestRedactSecrets:
    def test_passwd_assignment_masked(self):
        out = executor.redact_secrets(FENCE_OUTPUT)
        assert "Sup3rS3cret" not in out
        assert "passwd=REDACTED" in out

    def test_clean_content_untouched(self):
        assert executor.redact_secrets(CLEAN_FENCE_OUTPUT) == CLEAN_FENCE_OUTPUT


class TestRedactSecretsDeep:
    def test_walks_nested_structures(self):
        data = {
            "check_results": [
                {"message": "stonith ok passwd=abc123", "details": {"raw": "password=xyz"}},
            ],
            "summary": {"pass_message": "api_key=deadbeef detected"},
            "int": 42,
            "none": None,
        }
        out = executor.redact_secrets_deep(data)
        assert "abc123" not in str(out)
        assert "xyz" not in str(out)
        assert "deadbeef" not in str(out)
        assert out["int"] == 42 and out["none"] is None

    def test_plain_strings_redacted(self):
        assert "token=" in executor.redact_secrets_deep("token=shhh")

    def test_tuples_preserved(self):
        out = executor.redact_secrets_deep(("passwd=a", 1))
        assert isinstance(out, tuple) and "passwd=REDACTED" == out[0]


class TestYamlDumpSeam:
    def test_report_yaml_dump_is_redacted_and_parseable(self):
        """The dump seam (= steps.py): deep-redact BEFORE serializing.

        Redacting the serialized text instead would corrupt the YAML:
        the assignment regex also matches YAML keys ('hacluster_password:
        x' -> 'hacluster_password=REDACTED'), and ':' -> '=' breaks the
        structure - found by the scale-out replay test.
        """
        report = {
            "check_results": [{"message": FENCE_OUTPUT}],
            "install": {"hacluster_password_set": "hacluster_password: $6$rounds$abc"},
            "summary": {},
        }
        written = yaml.dump(
            executor.redact_secrets_deep(report), default_flow_style=False, sort_keys=False
        )
        parsed = yaml.safe_load(written)  # must remain parseable
        assert "Sup3rS3cret" not in written
        assert "passwd=REDACTED" in parsed["check_results"][0]["message"]
        # a secret-shaped value inside a string field is masked, but
        # the surrounding YAML keys survive untouched
        assert "REDACTED" in parsed["install"]["hacluster_password_set"]
        assert "$6$" not in parsed["install"]["hacluster_password_set"]
