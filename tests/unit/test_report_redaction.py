"""Generated reports must not carry credentials (SEC-3).

The recording path was enforced (0600 + _redact_secrets), but reports
were clean only by convention: collected pcs stonith config can carry
literal fence credentials. The YAML dump and the PDF render seam now
redact by enforcement.
"""

import yaml

from sap_cluster_checks import executor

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

    def test_json_member_masked(self):
        """R-2: '"passwd": "x"' hides behind the quote between key and
        colon - the plain assignment regex cannot see it."""
        out = executor.redact_secrets('{"username": "admin", "passwd": "Sup3rS3cret"}')
        assert "Sup3rS3cret" not in out
        assert '"passwd": "REDACTED"' in out

    def test_xml_nvpair_masked(self):
        """R-2: XML attribute pairs ('name="passwd" value="x"') hide the
        value behind the unrelated 'value' key."""
        out = executor.redact_secrets('<nvpair id="fence-ipmi" name="passwd" value="Sup3rS3cret"/>')
        assert "Sup3rS3cret" not in out
        assert 'name="passwd" value="REDACTED"' in out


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

    def test_secret_dict_key_value_replaced(self):
        """R-2 (re-review 2026-12-17): {'passwd': 's3cret'} passed
        unchanged - only 'passwd=x' TEXT was masked. The value under a
        secret-shaped key is the secret itself."""
        out = executor.redact_secrets_deep(
            {
                "stonith": {"passwd": "s3cret", "params": {"password": "p", "ip": "10.0.0.5"}},
                "cluster": "hana2",
            }
        )
        assert out["stonith"]["passwd"] == "REDACTED"
        assert out["stonith"]["params"]["password"] == "REDACTED"
        assert out["stonith"]["params"]["ip"] == "10.0.0.5"
        assert out["cluster"] == "hana2"

    def test_secret_keyed_bool_keeps_its_type(self):
        """hacluster_password is a bool in install status - a bool
        cannot leak a credential and the status icons read it."""
        out = executor.redact_secrets_deep({"hacluster_password": True, "token": None})
        assert out["hacluster_password"] is True
        assert out["token"] is None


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
