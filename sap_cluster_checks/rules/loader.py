"""Rule loading: YAML files -> RuleDefinition objects.

RulesLoadingMixin carries load_rules (CHK_*.yaml files; disabled and
corrupt files are skipped with a log line, never fatal) and
list_rules (the --list-rules summary). The loader is the only writer
of engine.rules.
"""

import logging
from typing import Dict, List

import yaml

from .handlers import CUSTOM_CHECK_HANDLERS, resolve_handler
from .models import RuleDefinition

logger = logging.getLogger(__name__)


def rule_definition_from_yaml(data: dict, default_check_id: str = None) -> RuleDefinition:
    """THE YAML -> RuleDefinition mapping (five-pillar M1.6): the loader
    and sap-hc --try-rule used to keep two hand-written copies - the
    try_rule one mapped only 8 of these fields, drifting on the next
    added field."""
    return RuleDefinition(
        check_id=data.get("check_id", default_check_id),
        version=data.get("version"),
        severity=data.get("severity", "WARNING"),
        description=data.get("description", ""),
        enabled=data.get("enabled", True),
        optional=data.get("optional", False),
        hana_nodes_only=data.get("hana_nodes_only", False),
        skip_standby=data.get("skip_standby", False),
        source_definitions=data.get("source_definitions", {}),
        parser=data.get("parser", {}),
        validation_logic=data.get("validation_logic", {}),
        topology_filter=data.get("topology_filter"),
        workload_filter=data.get("workload_filter"),
        raw_yaml=data,
    )


class RulesLoadingMixin:
    """Loads CHK_*.yaml rule files into RuleDefinition objects."""

    def load_rules(self) -> List[RuleDefinition]:
        """Load all CHK_*.yaml rule files."""
        self.rules = []

        if not self.rules_path.exists():
            logger.warning("Rules path does not exist: %s", self.rules_path)
            return self.rules

        rule_files = sorted(self.rules_path.glob("CHK_*.yaml"))
        logger.info("Found %d rule files in %s", len(rule_files), self.rules_path)

        for rule_file in rule_files:
            try:
                with open(rule_file, "r", encoding="utf-8") as f:
                    data = yaml.safe_load(f)

                if not data or not data.get("enabled", True):
                    logger.info("Skip %s (disabled)", rule_file.name)
                    continue

                rule = rule_definition_from_yaml(data, default_check_id=rule_file.stem)

                # M5: an unknown severity used to pass load and surface
                # as an anonymous KeyError inside the worker thread
                from .models import Severity

                if rule.severity not in [s.value for s in Severity]:
                    logger.warning(
                        "Skip %s: unknown severity %r (valid: %s)",
                        rule_file.name,
                        rule.severity,
                        ", ".join(s.value for s in Severity),
                    )
                    continue
                # Nice-to-have (external audit 2026-12-16): an empty
                # expectations list passes vacuously - every case 'holds'
                # without verifying anything. Detection rules and
                # custom_check handlers compute their verdict themselves
                # and are exempt (all three such rules are today).
                if (
                    not rule.validation_logic.get("expectations")
                    and rule.validation_logic.get("type") != "detection"
                    and not rule.validation_logic.get("custom_check")
                ):
                    logger.warning(
                        "Skip %s: empty expectations (add expectations or mark "
                        "type: detection / custom_check)",
                        rule_file.name,
                    )
                    continue
                # R-5 (re-review 2026-12-17): an unknown custom_check
                # name used to load fine and pass VACUOUSLY at run
                # time - resolve_handler returned None, the rule has no
                # expectations to fail, and match_mode 'all' with zero
                # failed expectations reads as PASSED. Same treatment
                # as the unknown severity: skip at load, with a named
                # reason and the registered handlers.
                if rule.validation_logic.get("custom_check") and (
                    resolve_handler(rule.validation_logic) is None
                ):
                    logger.warning(
                        "Skip %s: unknown custom_check %r (registered: %s)",
                        rule_file.name,
                        rule.validation_logic["custom_check"],
                        ", ".join(sorted(CUSTOM_CHECK_HANDLERS)),
                    )
                    continue
                self.rules.append(rule)
                logger.info("Load %s: %s", rule.check_id, rule.description)

            except Exception as e:
                logger.error("Failed to load %s: %s", rule_file.name, e)

        return self.rules

    def list_rules(self) -> List[Dict[str, str]]:
        """Return a summary list of loaded rules."""
        return [
            {
                "check_id": r.check_id,
                "severity": r.severity,
                "description": r.description,
                "enabled": r.enabled,
            }
            for r in self.rules
        ]
