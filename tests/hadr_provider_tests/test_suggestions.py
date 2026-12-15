"""Remediation text for HA/DR hook findings (coverage round 6).

The operator copies these commands; they must name the right file,
section, value, and restart step.
"""

from sap_cluster_checks.lib.hadr_provider.models import ArchType
from sap_cluster_checks.lib.hadr_provider.suggestions import (
    generate_fix_for_wrong_arch_hooks,
    generate_fix_for_wrong_value,
)


def test_wrong_value_names_section_key_and_restart():
    desc, cmd = generate_fix_for_wrong_value(
        "ha_dr_provider_chksrv", "action_on_lost", "stop", "ignore", "s4d"
    )
    assert desc == "Change 'action_on_lost' in [ha_dr_provider_chksrv] from 'ignore' to 'stop'."
    assert "/hana/shared/S4D/global/hdb/custom/config/global.ini" in cmd
    assert "action_on_lost = stop" in cmd
    assert "(as s4dadm)" in cmd
    assert "HDB stop && HDB start" in cmd


def test_angi_hook_on_a_legacy_setup_is_replaced_by_legacy_hooks():
    desc, cmd = generate_fix_for_wrong_arch_hooks(ArchType.LEGACY, "ha_dr_provider_hanasr", "s4d")
    assert "Remove ANGI hook [ha_dr_provider_hanasr]" in desc
    assert "[ha_dr_provider_SAPHanaSR]" in cmd
    assert "/hana/shared/S4D/" in cmd
