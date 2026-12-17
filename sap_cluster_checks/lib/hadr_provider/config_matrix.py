"""Configuration matrix for SAP HANA HA/DR provider hooks.

Determines the expected configuration based on:
- RHEL major version (8, 9, 10)
- Cluster topology (Scale-Up, Scale-Out)
- Resource agent package (ANGI: sap-hana-ha, Legacy: resource-agents-sap-hana[-scaleout])

Compatibility:
- RHEL 8:  Legacy only
- RHEL 9:  Both Legacy and ANGI
- RHEL 10: ANGI only
"""

from typing import List, Optional, Tuple

from .models import (
    ArchType,
    Topology,
    HookConfig,
    TraceConfig,
    SudoersEntry,
    ExpectedConfig,
)

# ---------------------------------------------------------------------------
# ANGI configuration (sap-hana-ha package, RHEL 9+)
# ---------------------------------------------------------------------------


def _angi_hooks() -> List[HookConfig]:
    return [
        HookConfig(
            section_name="ha_dr_provider_hanasr",
            provider="HanaSR",
            path="/usr/share/sap-hana-ha/",
            execution_order=1,
        ),
        HookConfig(
            section_name="ha_dr_provider_chksrv",
            provider="ChkSrv",
            path="/usr/share/sap-hana-ha/",
            execution_order=2,
            action_on_lost="stop",
            is_optional=True,
        ),
    ]


def _angi_trace() -> TraceConfig:
    return TraceConfig(
        entries={
            "ha_dr_hanasr": "info",
            "ha_dr_chksrv": "info",  # relevant when ChkSrv is configured
        }
    )


def _common_sudoers(
    sid: str,
    crm_attrs: str,
    hook_helper_example: str,
    hook_helper_desc: str,
) -> List[SudoersEntry]:
    """THE shared sudoers entries (M1.9, five-pillar review): _angi_sudoers
    and _legacy_sudoers hand-synced byte-identical F3/F4-anchored regexes
    (requiretty, crm_attribute, hookHelper); only the description/example
    cosmetics differ per architecture.

    F3/F4 (external audit 2026-12-16): every pattern is anchored to the
    sidadm and this SID's attributes now. The old unanchored forms
    matched ANY user's Defaults/grant for ANY hana_<sid> - deleting
    every sidadm line from the captured sudoers still validated clean
    (always-PASS exactly on the broken configs this check exists to
    catch), while the exact 'ALL=(ALL)' requirement CRITICIZED the
    valid 'ALL=(root)' style. Cmnd_Alias forms cannot name the sidadm
    on their own line, so they additionally require a sidadm grant
    line (also_requires) - an alias definition without a grant is not
    a permission.
    """
    sid_lower = sid.lower()
    grant = rf"{sid_lower}adm\s+ALL=\([^)]*\)\s+NOPASSWD:"
    return [
        SudoersEntry(
            # Match both styles:
            #   Defaults:s4dadm !requiretty          (direct user style)
            #   Defaults!ALIAS1, ALIAS2 !requiretty  (Cmnd_Alias style)
            # The alias form names its aliases in group 'aliases'; the
            # validator requires one of them in a sidadm grant line.
            line_pattern=rf"(Defaults:\s*{sid_lower}adm\s+.*!requiretty|Defaults!\s*(?P<aliases>\w+(?:\s*,\s*\w+)*)\s+.*!requiretty)",
            also_requires=grant,
            description="Disable requiretty for sidadm",
            example_line=f"Defaults:{sid_lower}adm !requiretty",
        ),
        SudoersEntry(
            # Match multiple sudoers styles (run-as user is any
            # '(ALL)'/'(root)' style; attributes are the wildcard or
            # this SID):
            #   s4dadm ALL=(ALL) NOPASSWD: /usr/sbin/crm_attribute -n hana_*
            #   s4dadm ALL=(root) NOPASSWD: ..., /usr/sbin/crm_attribute -n hana_s4d_*
            #   s4dadm ALL=(ALL) NOPASSWD: /usr/sbin/crm_attribute -n hana_s4d_site_srHook_*
            #   Cmnd_Alias S4D_CMDS = /usr/sbin/crm_attribute -n hana_s4d_*
            line_pattern=rf"({sid_lower}adm\s+ALL=\([^)]*\)\s+NOPASSWD:.*crm_attribute\s+-n\s+hana_(?:\*|{sid_lower}_)|Cmnd_Alias\s+(?P<aliases>\w+)\s*=.*crm_attribute.*hana_(?:\*|{sid_lower}_))",
            also_requires=grant,
            description=f"Allow crm_attribute for {crm_attrs} attributes",
            example_line=f"{sid_lower}adm ALL=(ALL) NOPASSWD: /usr/sbin/crm_attribute -n {crm_attrs}",
        ),
        SudoersEntry(
            # Match both styles (run-as user is any '(ALL)'/'(root)'
            # style, F4; the alias form requires a sidadm grant):
            #   s4dadm ALL=(ALL) NOPASSWD: /usr/sbin/SAPHanaSR-hookHelper
            #   Cmnd_Alias FENCE = /usr/sbin/SAPHanaSR-hookHelper --sid=S4D --case=*
            # follow-up review 2026-12-17: the alias form must name THIS
            # SID (--sid=<SID>); an alias for another SID's hookHelper
            # is no permission for this one
            line_pattern=rf"({sid_lower}adm\s+ALL=\([^)]*\)\s+NOPASSWD:.*SAPHanaSR-hookHelper|Cmnd_Alias\s+(?P<aliases>\w+)\s*=\s*/usr/(?:s?bin)/SAPHanaSR-hookHelper\b[^\n]*--sid={sid_lower}\b)",
            also_requires=grant,
            description=hook_helper_desc,
            example_line=hook_helper_example,
            is_optional=True,
        ),
    ]


def _angi_sudoers(sid: str) -> List[SudoersEntry]:
    return _common_sudoers(
        sid,
        crm_attrs="hana_*",
        hook_helper_example=f"{sid.lower()}adm ALL=(ALL) NOPASSWD: /usr/bin/SAPHanaSR-hookHelper",
        hook_helper_desc="Allow SAPHanaSR-hookHelper (required when action_on_lost=fence)",
    )


_ANGI_PROVIDER_FILES = [
    "/usr/share/sap-hana-ha/HanaSR.py",
]


# ---------------------------------------------------------------------------
# Legacy configuration (resource-agents-sap-hana[-scaleout], RHEL 8/9)
# ---------------------------------------------------------------------------


def _legacy_hooks() -> List[HookConfig]:
    return [
        HookConfig(
            section_name="ha_dr_provider_SAPHanaSR",
            provider="SAPHanaSR",
            path="/usr/share/SAPHanaSR",
            execution_order=1,
        ),
        HookConfig(
            section_name="ha_dr_provider_suschksrv",
            provider="susChkSrv",
            path="/usr/share/SAPHanaSR",
            execution_order=3,
            action_on_lost="stop",
            is_optional=True,
        ),
    ]


def _legacy_trace() -> TraceConfig:
    return TraceConfig(
        entries={
            "ha_dr_saphanasr": "info",
        }
    )


def _legacy_sudoers(sid: str) -> List[SudoersEntry]:
    # F3/F4 (external audit 2026-12-16): anchored via the shared builder
    # - sidadm user, this SID's attributes, any '(ALL)'/'(root)' run-as
    # style, and Cmnd_Alias forms only with a sidadm grant line.
    return _common_sudoers(
        sid,
        crm_attrs=f"hana_{sid.lower()}_*",
        hook_helper_example=f"{sid.lower()}adm ALL=(ALL) NOPASSWD: /usr/sbin/SAPHanaSR-hookHelper *",
        hook_helper_desc="Allow SAPHanaSR-hookHelper",
    )


_LEGACY_PROVIDER_FILES = [
    "/usr/share/SAPHanaSR/SAPHanaSR.py",
]


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def expected_hooks(arch_type) -> List[HookConfig]:
    """THE hook expectation table per architecture (M1.9, five-pillar
    review): the validator's wrong-arch detection derives its section
    lists from here - a hook rename used to need three coordinated
    edits (this table, the validator, the suggestions)."""
    from .models import ArchType

    if arch_type == ArchType.ANGI:
        return _angi_hooks()
    return _legacy_hooks()


def expected_trace(arch_type) -> TraceConfig:
    """THE trace expectation table per architecture (S-4, re-review
    2026-12-17): the suggestions' wrong-arch fix text derives its
    [trace] block from here - it used to hand-copy the entries."""
    from .models import ArchType

    if arch_type == ArchType.ANGI:
        return _angi_trace()
    return _legacy_trace()


def validate_rhel_arch_compatibility(rhel_major: int, arch_type: ArchType) -> Tuple[bool, str]:
    """Check whether the RHEL version supports the detected resource agent type.

    Returns (is_valid, message).
    """
    if rhel_major <= 8 and arch_type == ArchType.ANGI:
        return False, (
            f"RHEL {rhel_major} does not support the ANGI resource agent (sap-hana-ha). "
            "ANGI is available starting with RHEL 9. "
            "Use the legacy resource-agents-sap-hana package on RHEL 8."
        )
    if rhel_major >= 10 and arch_type == ArchType.LEGACY:
        return False, (
            f"RHEL {rhel_major} does not support legacy resource agents "
            "(resource-agents-sap-hana / resource-agents-sap-hana-scaleout). "
            "Install the sap-hana-ha (ANGI) package on RHEL 10."
        )
    return True, ""


# S-8 (re-review 2026-12-17): the parsed keys that carry the resource
# agent package versions - phase_hooks and the hadr handler had
# hand-synced copies
AGENT_PACKAGE_KEYS = (
    "sap_hana_ha_version",
    "resource_agents_sap_hana",
    "resource_agents_sap_hana_scaleout",
)


def detect_arch_type(installed_packages: List[str]) -> Optional[ArchType]:
    """Detect the resource agent architecture from installed package names.

    Args:
        installed_packages: List of package name strings (may include version suffixes).

    Returns:
        ArchType.ANGI if sap-hana-ha is found,
        ArchType.LEGACY if resource-agents-sap-hana[-scaleout] is found,
        None if neither is detected.
    """
    for pkg in installed_packages:
        if pkg.startswith("sap-hana-ha"):
            return ArchType.ANGI
    for pkg in installed_packages:
        if pkg.startswith("resource-agents-sap-hana"):
            return ArchType.LEGACY
    return None


def get_expected_config(
    rhel_major: int,
    topology: Topology,
    arch_type: ArchType,
    sid: str,
) -> ExpectedConfig:
    """Return the expected HA/DR provider configuration for a given environment.

    Args:
        rhel_major: RHEL major version (8, 9, 10).
        topology: Scale-Up or Scale-Out.
        arch_type: ANGI or Legacy.
        sid: SAP SID (e.g. "S4D").

    Returns:
        ExpectedConfig with all expected hooks, trace, sudoers, and provider files.

    Raises:
        ValueError: If the RHEL/arch combination is unsupported.
    """
    valid, msg = validate_rhel_arch_compatibility(rhel_major, arch_type)
    if not valid:
        raise ValueError(msg)

    if arch_type == ArchType.ANGI:
        return ExpectedConfig(
            arch_type=arch_type,
            topology=topology,
            rhel_major=rhel_major,
            hooks=expected_hooks(arch_type),
            trace=expected_trace(arch_type),
            sudoers_entries=_angi_sudoers(sid),
            provider_files=list(_ANGI_PROVIDER_FILES),
        )

    # Legacy -- hooks are identical for Scale-Up and Scale-Out
    return ExpectedConfig(
        arch_type=arch_type,
        topology=topology,
        rhel_major=rhel_major,
        hooks=expected_hooks(arch_type),
        trace=expected_trace(arch_type),
        sudoers_entries=_legacy_sudoers(sid),
        provider_files=list(_LEGACY_PROVIDER_FILES),
    )
