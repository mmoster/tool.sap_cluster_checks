"""Architecture-aware HA/DR provider hook validation (CHK_HADR_HOOKS).

HadrMixin holds the engine methods; handle_hadr is the registry
adapter. Uses context from prior checks (CHK_CLUSTER_TYPE,
CHK_PACKAGE_CONSISTENCY, CHK_HANA_INSTALLED), reconstructs the
combined output from new-style sos_extras files when the capture
lacks section markers, and turns validator findings into a
CRITICAL/WARNING result with remediation suggestions. Skips when
the context is missing (SOSreport analysis) - full validation needs
live access.

The _get_* helpers (rhel major, topology, sid, arch type) read the
engine's prior results; they live here because only the HA/DR
validation consumes them.
"""

import logging
import re
from pathlib import Path
from typing import Dict, Optional

from ..models import CheckResult, CheckStatus, RuleDefinition, Severity, get_rhel_major

logger = logging.getLogger(__name__)


def _glob_concat(directory, patterns: list, label: str) -> str:
    """Concatenate the contents of all captured files matching the
    sos_extras glob patterns, sorted, read failures debug-logged.
    THE shared reader (M1.12, five-pillar review): five hand-synced
    copies existed in the HADR reconstruction."""
    import glob as glob_module

    content = ""
    for pattern in patterns:
        for match in sorted(glob_module.glob(str(directory / pattern))):
            try:
                content += Path(match).read_text(encoding="utf-8")
            except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
                logger.debug("%s reconstruction read failed: %s", label, e)
    return content


def handle_hadr(engine, rule, parsed, node, output):
    """Registry adapter: hadr validation needs the raw output."""
    return engine._validate_hadr_hooks(rule, parsed, node, output)


class HadrMixin:
    """HA/DR hook validation and its context helpers."""

    def _validate_hadr_hooks(
        self, rule: RuleDefinition, _parsed: Dict, node: str, raw_output: str
    ) -> CheckResult:
        """Architecture-aware HA/DR provider hook validation.

        Uses context from prior checks (CHK_CLUSTER_TYPE, CHK_PACKAGE_CONSISTENCY,
        CHK_HANA_INSTALLED) plus the collected raw_output (global.ini, sudoers,
        provider files, packages, RHEL version).

        Skips when running from SOSreport (insufficient data).
        """
        try:
            from ...lib.hadr_provider import (
                has_required_data,
                parse_collected_output,
                get_expected_config,
                validate_rhel_arch_compatibility,
                HadrValidator,
            )
        except ImportError:
            return CheckResult(
                check_id=rule.check_id,
                description=rule.description,
                status=CheckStatus.SKIPPED,
                severity=Severity[rule.severity],
                message="hadr_provider module not available (check HA_DR_PROVIDER installation)",
                node=node,
            )

        # Skip if data is insufficient (SOSreport mode or empty output)
        if not has_required_data(raw_output):
            # Try reconstructing from individual sos_extras files (new-style, no script)
            reconstructed = self._reconstruct_hadr_from_extras(node)
            if reconstructed and has_required_data(reconstructed):
                raw_output = reconstructed
            else:
                return CheckResult(
                    check_id=rule.check_id,
                    description=rule.description,
                    status=CheckStatus.SKIPPED,
                    severity=Severity[rule.severity],
                    message="Skipped: requires SSH/local access (SOSreport data insufficient)",
                    node=node,
                )

        # Gather context from prior check results
        sid = self._get_hadr_sid()
        if not sid:
            return CheckResult(
                check_id=rule.check_id,
                description=rule.description,
                status=CheckStatus.SKIPPED,
                severity=Severity[rule.severity],
                message="Skipped: SID not detected (CHK_HANA_INSTALLED may have failed)",
                node=node,
            )

        # S-11 (re-review 2026-12-17): the capture's OWN package/RHEL
        # sections are consumed. rhel/arch used to come only from OTHER
        # checks (CHK_PACKAGE_CONSISTENCY), which can be absent while
        # the HADR capture itself carries the answer - the collected
        # fields were parsed and never read. The capture wins; the
        # other-check derivations stay as fallbacks.
        from ...lib.hadr_provider.config_matrix import detect_arch_type

        actual = parse_collected_output(raw_output, node, sid)
        arch_type = detect_arch_type(actual.installed_packages) or self._detect_hadr_arch_type()
        rhel_major = self._rhel_major_from(actual.rhel_version) or self._get_rhel_major()
        topology = self._get_hadr_topology()

        if arch_type is None:
            return CheckResult(
                check_id=rule.check_id,
                description=rule.description,
                status=CheckStatus.SKIPPED,
                severity=Severity[rule.severity],
                message="Skipped: resource agent package not detected (sap-hana-ha / resource-agents-sap-hana)",
                node=node,
            )

        # Validate RHEL/arch compatibility
        compatible, compat_msg = validate_rhel_arch_compatibility(rhel_major, arch_type)
        if not compatible:
            return CheckResult(
                check_id=rule.check_id,
                description=rule.description,
                status=CheckStatus.FAILED,
                severity=Severity.CRITICAL,
                message=compat_msg,
                details={"rhel_major": rhel_major, "arch_type": arch_type.value},
                node=node,
            )

        # Get expected config (actual was parsed once above - S-11)
        expected = get_expected_config(rhel_major, topology, arch_type, sid)

        # Validate
        findings = HadrValidator().validate(actual, expected)

        if not findings:
            return CheckResult(
                check_id=rule.check_id,
                description=rule.description,
                status=CheckStatus.PASSED,
                severity=Severity.INFO,
                message=(
                    f"HA/DR hooks correctly configured "
                    f"({arch_type.value}, {topology.value}, RHEL {rhel_major})"
                ),
                details={
                    "arch_type": arch_type.value,
                    "topology": topology.value,
                    "rhel_major": rhel_major,
                    "hooks": [h.section_name for h in expected.hooks if not h.is_optional],
                },
                node=node,
            )

        # Build result with findings
        critical_findings = [f for f in findings if f.severity == "CRITICAL"]
        warning_findings = [f for f in findings if f.severity == "WARNING"]
        info_findings = [f for f in findings if f.severity == "INFO"]

        max_severity = (
            "CRITICAL" if critical_findings else ("WARNING" if warning_findings else "INFO")
        )

        messages = [f"[{f.severity}] {f.what_is_wrong}" for f in findings if f.severity != "INFO"]
        summary = "\n           ".join(messages)
        if len(messages) > 5:
            summary = "\n           ".join(messages[:5])
            summary += f"\n           (+{len(messages) - 5} more)"

        return CheckResult(
            check_id=rule.check_id,
            description=rule.description,
            status=CheckStatus.FAILED if max_severity != "INFO" else CheckStatus.PASSED,
            severity=Severity[max_severity],
            message=summary or f"HA/DR hooks: {len(info_findings)} info note(s)",
            details={
                "arch_type": arch_type.value,
                "topology": topology.value,
                "rhel_major": rhel_major,
                "findings": [
                    {
                        "category": f.category,
                        "severity": f.severity,
                        "what_is_wrong": f.what_is_wrong,
                        "expected": f.expected_value,
                        "actual": f.actual_value,
                        "fix": f.fix_description,
                        "fix_command": f.fix_command,
                    }
                    for f in findings
                ],
                "total_findings": len(findings),
                "critical_count": len(critical_findings),
                "warning_count": len(warning_findings),
                "info_count": len(info_findings),
            },
            node=node,
        )

    def _reconstruct_hadr_from_extras(self, node: str) -> Optional[str]:
        """Reconstruct combined HADR output from individual sos_extras files.

        New-style SOSreports (without the sap-ha-collect-hadr script) store
        each command's output as a separate file in sos_commands/sos_extras/sap_hana_ha/.
        This method reads those files and reassembles them with section markers
        so the existing parser pipeline works unchanged.

        File naming convention: sos_extras replaces '/' with '.' and spaces with '_'.
        """
        node_sos = self._resolve_node_sosreport_dir(node)
        if not node_sos:
            return None

        extras_dir = node_sos / "sos_commands" / "sos_extras" / "sap_hana_ha"
        if not extras_dir.is_dir():
            return None

        sections = []

        # === GLOBAL_INI ===
        # cat /hana/shared/*/global/hdb/custom/config/global.ini
        # cat /usr/sap/*/SYS/global/hdb/custom/config/global.ini
        global_ini_content = _glob_concat(extras_dir, ["cat_*global.ini*"], "global.ini")
        sections.append("=== GLOBAL_INI ===")
        sections.append(global_ini_content)

        # === SUDOERS ===
        # cat /etc/sudoers.d/20-saphana /etc/sudoers.d/*sap* /etc/sudoers.d/*hana*
        sudoers_content = _glob_concat(extras_dir, ["cat_*sudoers*"], "sudoers")
        sections.append("=== SUDOERS ===")
        sections.append(sudoers_content)

        # === PROVIDER_FILES ===
        # ls /usr/share/sap-hana-ha/HanaSR.py /usr/share/SAPHanaSR/SAPHanaSR.py
        provider_content = _glob_concat(
            extras_dir, ["ls_*sap-hana-ha*", "ls_*SAPHanaSR*"], "provider file"
        )
        sections.append("=== PROVIDER_FILES ===")
        sections.append(provider_content)

        # === PACKAGES ===
        # rpm -q sap-hana-ha resource-agents-sap-hana ...
        packages_content = _glob_concat(
            extras_dir, ["rpm_*sap-hana*", "rpm_*resource-agents-sap-hana*"], "packages"
        )
        sections.append("=== PACKAGES ===")
        sections.append(packages_content)

        # === RHEL ===
        # cat /etc/redhat-release
        rhel_content = _glob_concat(extras_dir, ["cat_*redhat-release*"], "redhat-release")
        sections.append("=== RHEL ===")
        sections.append(rhel_content)

        result = "\n".join(sections)

        # Only return if we found at least global.ini data (minimum for useful analysis)
        if not global_ini_content.strip():
            return None

        return result

    @staticmethod
    def _rhel_major_from(rhel_version: str):
        """RHEL major from the HADR capture's own RHEL section (S-11),
        or None when the capture does not carry it."""
        if not rhel_version:
            return None
        m = re.match(r"^(\d+)", str(rhel_version).strip())
        return int(m.group(1)) if m else None

    def _get_rhel_major(self) -> int:
        """Get RHEL major version from access config or prior results
        (the FALLBACK - the HADR capture's own section wins, S-11)."""
        result = get_rhel_major(self.access_config)
        if result != 9:
            return result
        # Fallback: check CHK_PACKAGE_CONSISTENCY results for el<N> in package names
        for r in self.results:
            if r.check_id == "CHK_PACKAGE_CONSISTENCY" and r.details:
                parsed = r.details.get("parsed", {})
                for _key, val in parsed.items():
                    if val:
                        el_match = re.search(r"\.el(\d+)", str(val))
                        if el_match:
                            return int(el_match.group(1))
        return 9  # Safe default (RHEL 9 supports both ANGI and Legacy)

    def _get_hadr_topology(self):
        """Get cluster topology from CHK_CLUSTER_TYPE result."""
        from ...lib.hadr_provider.models import Topology

        for result in self.results:
            if result.check_id == "CHK_CLUSTER_TYPE" and result.details:
                ct = result.details.get("cluster_type", "Scale-Up")
                if ct == "Scale-Out":
                    return Topology.SCALE_OUT
        return Topology.SCALE_UP

    def _get_hadr_sid(self) -> str:
        """Get SID from CHK_HANA_INSTALLED result."""
        for result in self.results:
            if result.check_id == "CHK_HANA_INSTALLED" and result.details:
                parsed = result.details.get("parsed", {})
                sid = parsed.get("sid")
                if sid:
                    return sid
        # Fallback: try the cluster config
        resource_config = self.get_cluster_resources_config()
        return resource_config.get("sid", "")

    def _detect_hadr_arch_type(self):
        """Detect resource agent arch type from CHK_PACKAGE_CONSISTENCY results."""
        from ...lib.hadr_provider.config_matrix import detect_arch_type

        for result in self.results:
            if result.check_id == "CHK_PACKAGE_CONSISTENCY" and result.details:
                parsed = result.details.get("parsed", {})
                packages = []
                for key in (
                    "sap_hana_ha_version",
                    "resource_agents_sap_hana",
                    "resource_agents_sap_hana_scaleout",
                ):
                    val = parsed.get(key)
                    if val:
                        packages.append(val)
                arch = detect_arch_type(packages)
                if arch is not None:
                    return arch
        return None
