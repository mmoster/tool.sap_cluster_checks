"""Check dispatch manifest (extracted from rules/engine.py).

Declarative wiring of which health checks run in which step and phase:
the manifest (rules/check_dispatch.yaml) declares steps, sequential
phases, parallel check batches, optional topology filters, and gates.
This module owns the manifest data model and the loader/query interface
(CheckDispatch); RulesEngine executes what is declared here.

Importers should import from here directly (rules.dispatch), not via
rules.engine.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional

import yaml

from ..lib.compat import dataclass

if TYPE_CHECKING:
    # Type-only import (annotations are lazy via __future__): avoids a
    # runtime dependency on rules.engine, which owns RuleDefinition.
    from .engine import RuleDefinition


@dataclass
class DispatchCheckEntry:
    """A single check entry in a dispatch phase."""

    check_id: str = None
    topology: Any = "all"  # 'all', str, or list of str
    gate: Optional[str] = None

    def __post_init__(self):
        # Normalize topology to a list or 'all'
        if self.topology is None or self.topology == "all":
            self.topology = "all"
        elif isinstance(self.topology, str):
            self.topology = [self.topology]


@dataclass
class DispatchPhase:
    """A sequential phase within a dispatch step."""

    phase: int = 1
    parallel: bool = True
    gate: Optional[str] = None
    checks: List[DispatchCheckEntry] = None

    def __post_init__(self):
        if self.checks is None:
            self.checks = []


@dataclass
class DispatchStep:
    """A top-level dispatch step (config, pacemaker, sap)."""

    name: str = None
    step_number: int = 0
    phases: List[DispatchPhase] = None

    def __post_init__(self):
        if self.phases is None:
            self.phases = []


class CheckDispatch:
    """Loader and query interface for the check dispatch manifest.

    The dispatch manifest (rules/check_dispatch.yaml) declares which checks
    run in which step/phase, with optional topology filters and gates.
    """

    DEFAULT_MANIFEST = str(Path(__file__).parent / "check_dispatch.yaml")

    def __init__(self, manifest_path: str = None):
        self._manifest_path = manifest_path or self.DEFAULT_MANIFEST
        self._steps: Dict[str, DispatchStep] = {}
        self._loaded = False
        # Why load() returned False (None after a successful load):
        # missing file, YAML syntax error with position, wrong shape
        self.load_error: Optional[str] = None

    @property
    def loaded(self) -> bool:
        return self._loaded

    def load(self) -> bool:
        """Load the YAML manifest. Returns False when it cannot be used;
        load_error then says why (review finding R1: a YAML syntax
        error used to be reported as 'not found')."""
        path = Path(self._manifest_path)
        self.load_error = None
        if not path.exists():
            self.load_error = f"{path} not found"
            return False

        try:
            with open(path, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f)
        except (OSError, yaml.YAMLError) as e:
            self.load_error = f"{path} cannot be read: {e}"
            return False

        if not data or not isinstance(data, dict):
            self.load_error = f"{path} is empty or not a mapping"
            return False

        for step_name, step_data in data.get("steps", {}).items():
            # F-17 (re-review 2026-12-17): a wrong manifest shape (steps
            # as a list, a step as a scalar) raised AttributeError deep
            # in the loop instead of the load_error path
            if not isinstance(step_data, dict):
                self.load_error = f"{path} step '{step_name}' is not a mapping"
                return False
            phases = []
            for phase_data in step_data.get("phases", []):
                if not isinstance(phase_data, dict):
                    self.load_error = f"{path} step '{step_name}' has a malformed phase"
                    return False
                checks = []
                for chk in phase_data.get("checks", []):
                    if not isinstance(chk, dict):
                        self.load_error = f"{path} step '{step_name}' has a malformed check entry"
                        return False
                    checks.append(
                        DispatchCheckEntry(
                            check_id=chk.get("check_id"),
                            topology=chk.get("topology", "all"),
                            gate=chk.get("gate"),
                        )
                    )
                phases.append(
                    DispatchPhase(
                        phase=phase_data.get("phase", 1),
                        parallel=phase_data.get("parallel", True),
                        gate=phase_data.get("gate"),
                        checks=checks,
                    )
                )
            self._steps[step_name] = DispatchStep(
                name=step_data.get("name", step_name),
                step_number=step_data.get("step_number", 0),
                phases=phases,
            )

        self._loaded = True
        return True

    def get_step(self, step_name: str) -> Optional[DispatchStep]:
        """Return the DispatchStep for a given step name, or None."""
        return self._steps.get(step_name)

    def get_phases(self, step_name: str, detected_topology: str = None) -> List[DispatchPhase]:
        """Return phases for a step, with checks filtered by topology.

        If detected_topology is provided, checks whose topology list does
        not include the detected topology are removed.  If detected_topology
        is None (not yet known), no filtering is applied.
        """
        step = self._steps.get(step_name)
        if not step:
            return []

        if detected_topology is None:
            return list(step.phases)

        filtered_phases = []
        for phase in step.phases:
            filtered_checks = []
            for chk in phase.checks:
                if chk.topology == "all" or detected_topology in chk.topology:
                    filtered_checks.append(chk)
            # Keep the phase even if empty (gate may still matter)
            filtered_phases.append(
                DispatchPhase(
                    phase=phase.phase,
                    parallel=phase.parallel,
                    gate=phase.gate,
                    checks=filtered_checks,
                )
            )
        return filtered_phases

    def get_all_check_ids(self, step_name: str) -> List[str]:
        """All check IDs in a step (unfiltered), for summary display."""
        step = self._steps.get(step_name)
        if not step:
            return []
        ids = []
        for phase in step.phases:
            for chk in phase.checks:
                if chk.check_id not in ids:
                    ids.append(chk.check_id)
        return ids

    def get_step_name(self, step_name: str) -> str:
        """Return the display name for a step."""
        step = self._steps.get(step_name)
        return step.name if step else step_name

    def get_step_number(self, step_name: str) -> int:
        """Return the step number for a step."""
        step = self._steps.get(step_name)
        return step.step_number if step else 0

    def validate_against_rules(
        self, loaded_rules: List[RuleDefinition], known_gates: set = None
    ) -> List[str]:
        """Cross-reference manifest vs loaded YAML rules. Return warnings."""
        warnings = []
        loaded_ids = {r.check_id for r in loaded_rules}

        # Checks in manifest but not in loaded rules
        manifest_ids = set()
        manifest_gates = set()
        for step in self._steps.values():
            for phase in step.phases:
                if phase.gate:
                    manifest_gates.add(phase.gate)
                for chk in phase.checks:
                    manifest_ids.add(chk.check_id)
                    if getattr(chk, "gate", None):
                        manifest_gates.add(chk.gate)

        for cid in sorted(manifest_ids - loaded_ids):
            warnings.append(
                f"Dispatch manifest references '{cid}' but no matching YAML rule file was loaded"
            )

        for cid in sorted(loaded_ids - manifest_ids):
            warnings.append(
                f"Rule file '{cid}' exists but is not referenced in the dispatch manifest"
            )

        # Gate names must match a registered gate: an unknown gate fails
        # OPEN at runtime (checks run that should be gated) and was
        # completely silent before - name the drift here
        # (review round 2, E1)
        if known_gates is not None:
            for gate in sorted(manifest_gates - set(known_gates)):
                warnings.append(
                    f"Dispatch manifest gates '{gate}' but no such gate is "
                    "registered - it fails open at runtime; fix the name"
                )

        return warnings
