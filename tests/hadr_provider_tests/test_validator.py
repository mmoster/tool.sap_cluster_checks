"""Tests for the validation engine."""

from pathlib import Path

from sap_cluster_checks.lib.hadr_provider.models import ArchType, Topology
from sap_cluster_checks.lib.hadr_provider.config_matrix import get_expected_config
from sap_cluster_checks.lib.hadr_provider.collector import parse_collected_output
from sap_cluster_checks.lib.hadr_provider.validator import HadrValidator


FIXTURES = Path(__file__).parent / "fixtures"


def _build_raw(global_ini="", sudoers="", provider_files="", packages="", rhel=""):
    parts = []
    parts.append("=== GLOBAL_INI ===")
    parts.append(global_ini)
    parts.append("=== SUDOERS ===")
    parts.append(sudoers)
    parts.append("=== PROVIDER_FILES ===")
    parts.append(provider_files)
    parts.append("=== PACKAGES ===")
    parts.append(packages)
    parts.append("=== RHEL ===")
    parts.append(rhel)
    return "\n".join(parts)


class TestAngiAllGood:
    """ANGI config with everything correct -- should produce no findings."""

    def test_no_findings(self):
        global_ini = (FIXTURES / "global_ini_angi_ok.txt").read_text()
        sudoers = (FIXTURES / "sudoers_angi.txt").read_text()
        raw = _build_raw(
            global_ini=global_ini,
            sudoers=sudoers,
            provider_files="/usr/share/sap-hana-ha/HanaSR.py",
        )
        actual = parse_collected_output(raw, "node1", "S4D")
        expected = get_expected_config(9, Topology.SCALE_UP, ArchType.ANGI, "S4D")

        findings = HadrValidator().validate(actual, expected)
        assert len(findings) == 0


class TestLegacyAllGood:
    """Legacy config with everything correct."""

    def test_no_findings(self):
        global_ini = (FIXTURES / "global_ini_legacy_ok.txt").read_text()
        sudoers = (FIXTURES / "sudoers_legacy.txt").read_text()
        raw = _build_raw(
            global_ini=global_ini,
            sudoers=sudoers,
            provider_files="/usr/share/SAPHanaSR/SAPHanaSR.py",
        )
        actual = parse_collected_output(raw, "node1", "S4D")
        expected = get_expected_config(8, Topology.SCALE_UP, ArchType.LEGACY, "S4D")

        findings = HadrValidator().validate(actual, expected)
        # Only finding should be the migration hint (RHEL 8 doesn't trigger it)
        assert len(findings) == 0

    def test_rhel9_legacy_migration_hint(self):
        """RHEL 9 with legacy should produce an INFO migration hint."""
        global_ini = (FIXTURES / "global_ini_legacy_ok.txt").read_text()
        sudoers = (FIXTURES / "sudoers_legacy.txt").read_text()
        raw = _build_raw(
            global_ini=global_ini,
            sudoers=sudoers,
            provider_files="/usr/share/SAPHanaSR/SAPHanaSR.py",
        )
        actual = parse_collected_output(raw, "node1", "S4D")
        expected = get_expected_config(9, Topology.SCALE_UP, ArchType.LEGACY, "S4D")

        findings = HadrValidator().validate(actual, expected)
        info_findings = [f for f in findings if f.severity == "INFO"]
        assert len(info_findings) == 1
        assert (
            "migration" in info_findings[0].what_is_wrong.lower()
            or "migrating" in info_findings[0].fix_description.lower()
        )


class TestMissingHooks:
    """No HA/DR hooks configured at all."""

    def test_missing_main_hook_critical(self):
        global_ini = (FIXTURES / "global_ini_missing.txt").read_text()
        raw = _build_raw(global_ini=global_ini)
        actual = parse_collected_output(raw, "node1", "S4D")
        expected = get_expected_config(9, Topology.SCALE_UP, ArchType.ANGI, "S4D")

        findings = HadrValidator().validate(actual, expected)
        critical = [f for f in findings if f.severity == "CRITICAL"]
        # At least the main hook should be CRITICAL
        main_hook = [f for f in critical if "ha_dr_provider_hanasr" in f.what_is_wrong]
        assert len(main_hook) >= 1

    def test_missing_chksrv_warning(self):
        global_ini = (FIXTURES / "global_ini_missing.txt").read_text()
        raw = _build_raw(global_ini=global_ini)
        actual = parse_collected_output(raw, "node1", "S4D")
        expected = get_expected_config(9, Topology.SCALE_UP, ArchType.ANGI, "S4D")

        findings = HadrValidator().validate(actual, expected)
        chksrv = [
            f
            for f in findings
            if "chksrv" in f.what_is_wrong.lower() and f.category == "global_ini"
        ]
        assert len(chksrv) >= 1
        assert chksrv[0].severity == "WARNING"


class TestWrongArchitecture:
    """Legacy hooks present when ANGI is expected."""

    def test_wrong_arch_critical(self):
        global_ini = (FIXTURES / "global_ini_wrong_arch.txt").read_text()
        raw = _build_raw(global_ini=global_ini)
        actual = parse_collected_output(raw, "node1", "S4D")
        expected = get_expected_config(9, Topology.SCALE_UP, ArchType.ANGI, "S4D")

        findings = HadrValidator().validate(actual, expected)
        wrong_arch = [
            f
            for f in findings
            if "legacy" in f.what_is_wrong.lower() or "Legacy" in f.what_is_wrong
        ]
        assert len(wrong_arch) >= 1
        assert all(f.severity == "CRITICAL" for f in wrong_arch)

    def test_wrong_arch_has_fix_command(self):
        global_ini = (FIXTURES / "global_ini_wrong_arch.txt").read_text()
        raw = _build_raw(global_ini=global_ini)
        actual = parse_collected_output(raw, "node1", "S4D")
        expected = get_expected_config(9, Topology.SCALE_UP, ArchType.ANGI, "S4D")

        findings = HadrValidator().validate(actual, expected)
        wrong_arch = [
            f
            for f in findings
            if "legacy" in f.what_is_wrong.lower() or "Legacy" in f.what_is_wrong
        ]
        for f in wrong_arch:
            assert f.fix_command  # Must have fix suggestion
            assert "HanaSR" in f.fix_command  # Should suggest ANGI config


class TestMissingSudoers:
    """Sudoers entries missing."""

    def test_missing_crm_attribute_critical(self):
        global_ini = (FIXTURES / "global_ini_angi_ok.txt").read_text()
        raw = _build_raw(
            global_ini=global_ini,
            sudoers="",  # empty sudoers
            provider_files="/usr/share/sap-hana-ha/HanaSR.py",
        )
        actual = parse_collected_output(raw, "node1", "S4D")
        expected = get_expected_config(9, Topology.SCALE_UP, ArchType.ANGI, "S4D")

        findings = HadrValidator().validate(actual, expected)
        sudoers_findings = [f for f in findings if f.category == "sudoers"]
        # requiretty and crm_attribute should both be CRITICAL
        critical_sudoers = [f for f in sudoers_findings if f.severity == "CRITICAL"]
        assert len(critical_sudoers) >= 2


class TestMissingProviderFiles:
    """Provider files not found on disk."""

    def test_missing_provider_file_critical(self):
        global_ini = (FIXTURES / "global_ini_angi_ok.txt").read_text()
        sudoers = (FIXTURES / "sudoers_angi.txt").read_text()
        raw = _build_raw(
            global_ini=global_ini,
            sudoers=sudoers,
            provider_files="",  # no files found
        )
        actual = parse_collected_output(raw, "node1", "S4D")
        expected = get_expected_config(9, Topology.SCALE_UP, ArchType.ANGI, "S4D")

        findings = HadrValidator().validate(actual, expected)
        file_findings = [f for f in findings if f.category == "provider_file"]
        assert len(file_findings) == 1
        assert file_findings[0].severity == "CRITICAL"
        assert "sap-hana-ha" in file_findings[0].fix_command


class TestMissingTrace:
    """Trace entries missing."""

    def test_missing_trace_warning(self):
        # ANGI hooks present but no trace section
        raw = _build_raw(
            global_ini=(
                "[ha_dr_provider_hanasr]\n"
                "provider = HanaSR\n"
                "path = /usr/share/sap-hana-ha/\n"
                "execution_order = 1\n"
            ),
            sudoers=(FIXTURES / "sudoers_angi.txt").read_text(),
            provider_files="/usr/share/sap-hana-ha/HanaSR.py",
        )
        actual = parse_collected_output(raw, "node1", "S4D")
        expected = get_expected_config(9, Topology.SCALE_UP, ArchType.ANGI, "S4D")

        findings = HadrValidator().validate(actual, expected)
        trace_findings = [f for f in findings if f.category == "trace"]
        assert len(trace_findings) >= 1
        assert all(f.severity == "WARNING" for f in trace_findings)


class TestCaseInsensitiveSections:
    """Section names in global.ini are case-insensitive for HANA."""

    def test_angi_mixed_case_sections(self):
        """[ha_dr_provider_HanaSR] should match expected [ha_dr_provider_hanasr]."""
        raw = _build_raw(
            global_ini=(
                "[ha_dr_provider_HanaSR]\n"
                "provider = HanaSR\n"
                "path = /usr/share/sap-hana-ha/\n"
                "execution_order = 1\n"
                "\n"
                "[ha_dr_provider_ChkSrv]\n"
                "provider = ChkSrv\n"
                "path = /usr/share/sap-hana-ha/\n"
                "execution_order = 2\n"
                "action_on_lost = stop\n"
                "\n"
                "[trace]\n"
                "ha_dr_hanasr = info\n"
                "ha_dr_chksrv = info\n"
            ),
            sudoers=(FIXTURES / "sudoers_angi.txt").read_text(),
            provider_files="/usr/share/sap-hana-ha/HanaSR.py",
        )
        actual = parse_collected_output(raw, "node1", "S4D")
        expected = get_expected_config(9, Topology.SCALE_UP, ArchType.ANGI, "S4D")

        findings = HadrValidator().validate(actual, expected)
        global_ini_findings = [f for f in findings if f.category == "global_ini"]
        assert len(global_ini_findings) == 0, (
            f"Expected no global_ini findings but got: "
            f"{[f.what_is_wrong for f in global_ini_findings]}"
        )

    def test_legacy_mixed_case_sections(self):
        """Mixed case legacy sections should still be recognized."""
        raw = _build_raw(
            global_ini=(
                "[ha_dr_provider_saphanasr]\n"
                "provider = SAPHanaSR\n"
                "path = /usr/share/SAPHanaSR\n"
                "execution_order = 1\n"
                "\n"
                "[trace]\n"
                "ha_dr_saphanasr = info\n"
            ),
            sudoers=(FIXTURES / "sudoers_legacy.txt").read_text(),
            provider_files="/usr/share/SAPHanaSR/SAPHanaSR.py",
        )
        actual = parse_collected_output(raw, "node1", "S4D")
        expected = get_expected_config(8, Topology.SCALE_UP, ArchType.LEGACY, "S4D")

        findings = HadrValidator().validate(actual, expected)
        # Main hook section should be found (no CRITICAL missing-section findings)
        missing_critical = [
            f
            for f in findings
            if "missing from global.ini" in f.what_is_wrong and f.severity == "CRITICAL"
        ]
        assert len(missing_critical) == 0, (
            f"Expected no CRITICAL missing section findings but got: "
            f"{[f.what_is_wrong for f in missing_critical]}"
        )


class TestCaseInsensitiveTrace:
    """Trace keys in global.ini are case-insensitive for HANA."""

    def test_mixed_case_trace_keys_no_warning(self):
        """ha_dr_HanaSR and ha_dr_ChkSrv should match ha_dr_hanasr/ha_dr_chksrv."""
        raw = _build_raw(
            global_ini=(
                "[ha_dr_provider_hanasr]\n"
                "provider = HanaSR\n"
                "path = /usr/share/sap-hana-ha/\n"
                "execution_order = 1\n"
                "\n"
                "[ha_dr_provider_chksrv]\n"
                "provider = ChkSrv\n"
                "path = /usr/share/sap-hana-ha/\n"
                "execution_order = 2\n"
                "action_on_lost = stop\n"
                "\n"
                "[trace]\n"
                "ha_dr_HanaSR = info\n"
                "ha_dr_ChkSrv = info\n"
            ),
            sudoers=(FIXTURES / "sudoers_angi.txt").read_text(),
            provider_files="/usr/share/sap-hana-ha/HanaSR.py",
        )
        actual = parse_collected_output(raw, "node1", "S4D")
        expected = get_expected_config(9, Topology.SCALE_UP, ArchType.ANGI, "S4D")

        findings = HadrValidator().validate(actual, expected)
        trace_findings = [f for f in findings if f.category == "trace"]
        assert len(trace_findings) == 0, (
            f"Expected no trace findings but got: {[f.what_is_wrong for f in trace_findings]}"
        )

    def test_uppercase_trace_keys_no_warning(self):
        """All-uppercase trace keys should also match."""
        raw = _build_raw(
            global_ini=(
                "[ha_dr_provider_hanasr]\n"
                "provider = HanaSR\n"
                "path = /usr/share/sap-hana-ha/\n"
                "execution_order = 1\n"
                "\n"
                "[trace]\n"
                "HA_DR_HANASR = info\n"
            ),
            sudoers=(FIXTURES / "sudoers_angi.txt").read_text(),
            provider_files="/usr/share/sap-hana-ha/HanaSR.py",
        )
        actual = parse_collected_output(raw, "node1", "S4D")
        expected = get_expected_config(9, Topology.SCALE_UP, ArchType.ANGI, "S4D")

        findings = HadrValidator().validate(actual, expected)
        trace_findings = [f for f in findings if f.category == "trace"]
        # ha_dr_hanasr should be found (case-insensitive), ha_dr_chksrv is
        # optional (ChkSrv hook not configured) so no trace warning expected
        hanasr_trace = [f for f in trace_findings if "hanasr" in f.what_is_wrong.lower()]
        assert len(hanasr_trace) == 0


class TestSudoersSapHaRole:
    """Sudoers entries in the format produced by the SAP HA Ansible role."""

    def test_per_command_nopasswd_format(self):
        """SAP HA role style: (ALL) NOPASSWD: /usr/sbin/crm_attribute -n hana_..."""
        sudoers = (
            "Defaults!/usr/sbin/crm_attribute -n hana_s4d_site_srHook_DC1 "
            "-v SOK -t crm_config -s SAPHanaSR !requiretty\n"
            "s4dadm ALL=(ALL) NOPASSWD: /usr/sbin/crm_attribute -n hana_s4d_site_srHook_DC1 "
            "-v SOK -t crm_config -s SAPHanaSR, "
            "/usr/sbin/crm_attribute -n hana_s4d_site_srHook_DC1 "
            "-v SFAIL -t crm_config -s SAPHanaSR\n"
        )
        global_ini = (FIXTURES / "global_ini_angi_ok.txt").read_text()
        raw = _build_raw(
            global_ini=global_ini,
            sudoers=sudoers,
            provider_files="/usr/share/sap-hana-ha/HanaSR.py",
        )
        actual = parse_collected_output(raw, "node1", "S4D")
        expected = get_expected_config(9, Topology.SCALE_UP, ArchType.ANGI, "S4D")

        findings = HadrValidator().validate(actual, expected)
        sudoers_findings = [f for f in findings if f.category == "sudoers"]
        # crm_attribute should NOT be flagged as missing
        crm_findings = [f for f in sudoers_findings if "crm_attribute" in f.what_is_wrong]
        assert len(crm_findings) == 0, (
            f"Expected no crm_attribute findings but got: {[f.what_is_wrong for f in crm_findings]}"
        )


class TestExecutionOrderUniqueness:
    """execution_order values must be unique across hooks, but the specific value doesn't matter."""

    def test_different_execution_orders_no_warning(self):
        """Hooks with different execution_order values should produce no finding."""
        raw = _build_raw(
            global_ini=(
                "[ha_dr_provider_hanasr]\n"
                "provider = HanaSR\n"
                "path = /usr/share/sap-hana-ha/\n"
                "execution_order = 1\n"
                "\n"
                "[ha_dr_provider_chksrv]\n"
                "provider = ChkSrv\n"
                "path = /usr/share/sap-hana-ha/\n"
                "execution_order = 3\n"
                "action_on_lost = stop\n"
                "\n"
                "[trace]\n"
                "ha_dr_hanasr = info\n"
                "ha_dr_chksrv = info\n"
            ),
            sudoers=(FIXTURES / "sudoers_angi.txt").read_text(),
            provider_files="/usr/share/sap-hana-ha/HanaSR.py",
        )
        actual = parse_collected_output(raw, "node1", "S4D")
        expected = get_expected_config(9, Topology.SCALE_UP, ArchType.ANGI, "S4D")

        findings = HadrValidator().validate(actual, expected)
        eo_findings = [f for f in findings if "execution_order" in f.what_is_wrong]
        assert len(eo_findings) == 0, (
            f"Non-standard but unique execution_order should not produce findings, "
            f"got: {[f.what_is_wrong for f in eo_findings]}"
        )

    def test_swapped_execution_orders_no_warning(self):
        """SR=2, ChkSrv=1 is fine -- order doesn't matter, only uniqueness."""
        raw = _build_raw(
            global_ini=(
                "[ha_dr_provider_hanasr]\n"
                "provider = HanaSR\n"
                "path = /usr/share/sap-hana-ha/\n"
                "execution_order = 2\n"
                "\n"
                "[ha_dr_provider_chksrv]\n"
                "provider = ChkSrv\n"
                "path = /usr/share/sap-hana-ha/\n"
                "execution_order = 1\n"
                "action_on_lost = stop\n"
                "\n"
                "[trace]\n"
                "ha_dr_hanasr = info\n"
                "ha_dr_chksrv = info\n"
            ),
            sudoers=(FIXTURES / "sudoers_angi.txt").read_text(),
            provider_files="/usr/share/sap-hana-ha/HanaSR.py",
        )
        actual = parse_collected_output(raw, "node1", "S4D")
        expected = get_expected_config(9, Topology.SCALE_UP, ArchType.ANGI, "S4D")

        findings = HadrValidator().validate(actual, expected)
        eo_findings = [f for f in findings if "execution_order" in f.what_is_wrong]
        assert len(eo_findings) == 0

    def test_duplicate_execution_orders_warning(self):
        """Same execution_order on both hooks should produce a WARNING."""
        raw = _build_raw(
            global_ini=(
                "[ha_dr_provider_hanasr]\n"
                "provider = HanaSR\n"
                "path = /usr/share/sap-hana-ha/\n"
                "execution_order = 1\n"
                "\n"
                "[ha_dr_provider_chksrv]\n"
                "provider = ChkSrv\n"
                "path = /usr/share/sap-hana-ha/\n"
                "execution_order = 1\n"
                "action_on_lost = stop\n"
                "\n"
                "[trace]\n"
                "ha_dr_hanasr = info\n"
                "ha_dr_chksrv = info\n"
            ),
            sudoers=(FIXTURES / "sudoers_angi.txt").read_text(),
            provider_files="/usr/share/sap-hana-ha/HanaSR.py",
        )
        actual = parse_collected_output(raw, "node1", "S4D")
        expected = get_expected_config(9, Topology.SCALE_UP, ArchType.ANGI, "S4D")

        findings = HadrValidator().validate(actual, expected)
        dup_findings = [
            f
            for f in findings
            if "duplicate" in f.what_is_wrong.lower() and "execution_order" in f.what_is_wrong
        ]
        assert len(dup_findings) == 1
        assert dup_findings[0].severity == "WARNING"

    def test_legacy_different_execution_orders_no_warning(self):
        """Legacy hooks with non-standard but unique execution_order should pass."""
        raw = _build_raw(
            global_ini=(
                "[ha_dr_provider_SAPHanaSR]\n"
                "provider = SAPHanaSR\n"
                "path = /usr/share/SAPHanaSR\n"
                "execution_order = 5\n"
                "\n"
                "[ha_dr_provider_suschksrv]\n"
                "provider = susChkSrv\n"
                "path = /usr/share/SAPHanaSR\n"
                "execution_order = 10\n"
                "action_on_lost = stop\n"
                "\n"
                "[trace]\n"
                "ha_dr_saphanasr = info\n"
            ),
            sudoers=(FIXTURES / "sudoers_legacy.txt").read_text(),
            provider_files="/usr/share/SAPHanaSR/SAPHanaSR.py",
        )
        actual = parse_collected_output(raw, "node1", "S4D")
        expected = get_expected_config(8, Topology.SCALE_UP, ArchType.LEGACY, "S4D")

        findings = HadrValidator().validate(actual, expected)
        eo_findings = [f for f in findings if "execution_order" in f.what_is_wrong]
        assert len(eo_findings) == 0


class TestFindingSuggestions:
    """Verify all findings have non-empty fix descriptions and commands."""

    def test_all_findings_have_suggestions(self):
        # Use empty config to get maximum findings
        raw = _build_raw()
        actual = parse_collected_output(raw, "node1", "S4D")
        expected = get_expected_config(9, Topology.SCALE_UP, ArchType.ANGI, "S4D")

        findings = HadrValidator().validate(actual, expected)
        assert len(findings) > 0
        for f in findings:
            assert f.fix_description, f"Finding '{f.what_is_wrong}' has no fix_description"
            assert f.fix_command, f"Finding '{f.what_is_wrong}' has no fix_command"
            assert f.node == "node1"


class TestSudoersAnchoring:
    """F3/F4 (external audit 2026-12-16): sudoers validation must anchor
    to the sidadm and this SID's attributes. The old unanchored patterns
    matched any user's Defaults/grant for any hana_<sid> - deleting every
    sidadm line from the captured sudoers still validated clean
    (always-PASS exactly on the broken configs this check exists to
    catch), and the exact 'ALL=(ALL)' requirement CRITICIZED the valid
    'ALL=(root)' style."""

    FENCE_GLOBAL_INI = (
        (FIXTURES / "global_ini_angi_ok.txt")
        .read_text()
        .replace("action_on_lost = stop", "action_on_lost = fence")
    )

    def _sudoers_findings(self, global_ini, sudoers, arch=ArchType.ANGI, rhel=9):
        raw = _build_raw(
            global_ini=global_ini,
            sudoers=sudoers,
            provider_files="/usr/share/sap-hana-ha/HanaSR.py"
            if arch is ArchType.ANGI
            else "/usr/share/SAPHanaSR/SAPHanaSR.py",
        )
        actual = parse_collected_output(raw, "node1", "S4D")
        expected = get_expected_config(rhel, Topology.SCALE_UP, arch, "S4D")
        findings = HadrValidator().validate(actual, expected)
        return [f for f in findings if f.category == "sudoers"]

    def test_deleting_every_sidadm_line_produces_findings(self):
        """The audit's executed repro: with the sidadm lines gone, the
        check must NOT validate clean - every entry reports."""
        captured = (FIXTURES / "sudoers_angi.txt").read_text()
        without_sidadm = "\n".join(line for line in captured.splitlines() if "s4dadm" not in line)
        findings = self._sudoers_findings(self.FENCE_GLOBAL_INI, without_sidadm)
        descriptions = " | ".join(f.what_is_wrong for f in findings)
        assert "requiretty" in descriptions
        assert "crm_attribute" in descriptions
        assert "hookHelper" in descriptions
        assert all(f.severity == "CRITICAL" for f in findings), (
            "with action_on_lost=fence every sudoers entry is required"
        )

    def test_other_user_other_sid_grants_do_not_satisfy(self):
        """A sudoers granting everything to otheradm for another SID
        must not validate for S4D (the old always-PASS)."""
        sudoers = "\n".join(
            [
                "Defaults:otheradm !requiretty",
                "otheradm ALL=(ALL) NOPASSWD: /usr/sbin/crm_attribute -n hana_rh1_*",
                "otheradm ALL=(ALL) NOPASSWD: /usr/bin/SAPHanaSR-hookHelper",
            ]
        )
        findings = self._sudoers_findings(self.FENCE_GLOBAL_INI, sudoers)
        assert len(findings) == 3, "all three entries must report for a foreign config"

    def test_alias_without_sidadm_grant_is_not_a_permission(self):
        """Cmnd_Alias definitions alone (no sidadm grant line) must not
        satisfy the entries - an alias without a grant is not a
        permission."""
        sudoers = "\n".join(
            [
                "Defaults!S4D_CMDS !requiretty",
                "Cmnd_Alias S4D_CMDS = /usr/sbin/crm_attribute -n hana_s4d_*",
                "Cmnd_Alias FENCE = /usr/bin/SAPHanaSR-hookHelper --sid=S4D --case=*",
            ]
        )
        findings = self._sudoers_findings(self.FENCE_GLOBAL_INI, sudoers)
        assert len(findings) == 3

    def test_alias_with_sidadm_grant_validates(self):
        """The alias style is legitimate when the sidadm grant line
        references the aliases - no findings."""
        sudoers = "\n".join(
            [
                "Defaults!S4D_CMDS !requiretty",
                "Cmnd_Alias S4D_CMDS = /usr/sbin/crm_attribute -n hana_s4d_*",
                "Cmnd_Alias FENCE = /usr/bin/SAPHanaSR-hookHelper --sid=S4D --case=*",
                "s4dadm ALL=(ALL) NOPASSWD: S4D_CMDS, FENCE",
            ]
        )
        assert self._sudoers_findings(self.FENCE_GLOBAL_INI, sudoers) == []

    def test_requiretty_alias_must_be_granted_to_the_sidadm(self):
        """Follow-up review (2026-12-17), audit F3 leftover:
        'Defaults!OTHER_CMDS !requiretty' plus an UNRELATED sidadm grant
        validated as 'requiretty disabled' - also_requires accepted any
        sidadm grant, even one not using the alias."""
        sudoers = "\n".join(
            [
                "Defaults!OTHER_CMDS !requiretty",
                "Cmnd_Alias OTHER_CMDS = /usr/bin/true",
                "s4dadm ALL=(ALL) NOPASSWD: /usr/sbin/crm_attribute -n hana_s4d_*",
                "s4dadm ALL=(ALL) NOPASSWD: /usr/bin/SAPHanaSR-hookHelper --sid=S4D --case=*",
            ]
        )
        findings = self._sudoers_findings(self.FENCE_GLOBAL_INI, sudoers)
        assert [f.what_is_wrong for f in findings] == [
            "Sudoers entry missing: Disable requiretty for sidadm"
        ], "only requiretty is missing - OTHER_CMDS is not granted to s4dadm"

    def test_hookhelper_alias_for_another_sid_is_not_a_permission(self):
        """Follow-up review: the hookHelper Cmnd_Alias pattern did not
        check --sid=; an alias for ANOTHER SID's hookHelper (granted to
        s4dadm) validated as this SID's permission."""
        sudoers = "\n".join(
            [
                "Defaults:s4dadm !requiretty",
                "Cmnd_Alias FENCE = /usr/bin/SAPHanaSR-hookHelper --sid=RH1 --case=*",
                "s4dadm ALL=(ALL) NOPASSWD: /usr/sbin/crm_attribute -n hana_s4d_*, FENCE",
            ]
        )
        findings = self._sudoers_findings(self.FENCE_GLOBAL_INI, sudoers)
        assert len(findings) == 1
        assert "hookHelper" in findings[0].what_is_wrong

    def test_ansible_role_alias_style_validates(self):
        """The real community.sap_install layout (hana2 corpus): per-site
        crm_attribute aliases, one sidadm grant over all of them, and a
        Defaults! line over the same list."""
        sudoers = "\n".join(
            [
                "Cmnd_Alias SITE1_SOK = /usr/sbin/crm_attribute -n hana_s4d_site_srHook_SITE1 -v SOK -t crm_config -s SAPHanaSR",
                "Cmnd_Alias SITE2_SOK = /usr/sbin/crm_attribute -n hana_s4d_site_srHook_SITE2 -v SOK -t crm_config -s SAPHanaSR",
                "Cmnd_Alias FENCE = /usr/bin/SAPHanaSR-hookHelper --sid=S4D --case=*",
                "s4dadm ALL=(ALL) NOPASSWD: SITE1_SOK, SITE2_SOK, FENCE",
                "Defaults!SITE1_SOK, SITE2_SOK, FENCE !requiretty",
            ]
        )
        assert self._sudoers_findings(self.FENCE_GLOBAL_INI, sudoers) == []

    def test_root_runas_style_is_valid(self):
        """F4: 'ALL=(root)' is a valid run-as style - the old exact
        'ALL=(ALL)' pattern produced a wrong CRITICAL on it."""
        sudoers = "\n".join(
            [
                "Defaults:s4dadm !requiretty",
                "s4dadm ALL=(root) NOPASSWD: /usr/sbin/crm_attribute -n hana_s4d_*",
                "s4dadm ALL=(root) NOPASSWD: /usr/bin/SAPHanaSR-hookHelper --sid=S4D --case=*",
            ]
        )
        assert self._sudoers_findings(self.FENCE_GLOBAL_INI, sudoers) == []

    def test_other_sid_attributes_do_not_satisfy(self):
        """crm_attribute grants restricted to ANOTHER SID's attributes
        are not a permission for this SID's hooks."""
        sudoers = "\n".join(
            [
                "Defaults:s4dadm !requiretty",
                "s4dadm ALL=(ALL) NOPASSWD: /usr/sbin/crm_attribute -n hana_rh1_*",
                "s4dadm ALL=(ALL) NOPASSWD: /usr/bin/SAPHanaSR-hookHelper",
            ]
        )
        findings = self._sudoers_findings(self.FENCE_GLOBAL_INI, sudoers)
        assert any("crm_attribute" in f.what_is_wrong for f in findings), (
            "hana_rh1_* attributes must not satisfy the S4D crm_attribute entry"
        )

    def test_legacy_deleting_sidadm_lines_produces_findings(self):
        """The legacy variant carries the same anchoring."""
        captured = (FIXTURES / "sudoers_legacy.txt").read_text()
        without_sidadm = "\n".join(line for line in captured.splitlines() if "s4dadm" not in line)
        legacy_global_ini = self.FENCE_GLOBAL_INI.replace(
            "/usr/share/sap-hana-ha/", "/usr/share/SAPHanaSR/"
        ).replace("provider = HanaSR", "provider = SAPHanaSR")
        findings = self._sudoers_findings(
            legacy_global_ini, without_sidadm, arch=ArchType.LEGACY, rhel=8
        )
        assert len(findings) == 3
