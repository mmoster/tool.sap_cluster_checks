"""Version identity for sap_cluster_checks.

Single source of truth for the version string. The consolidation
(2026-12) continues sap_hana_healthcheck's v2 lineage: the merged tool
is v2.1.0 (SHC's refactored base + TSC's dispatch engine and checks).
v3.0.0 drops the generic `tool` import namespace - the import path now
matches the distribution name, a breaking change for direct importers.
v3.1.0 lands the Review Round 2 program: the complete correctness,
security and error-visibility backlog plus the SAP-workload extension
seam (ASCS/ERS-ready architecture).
v3.2.0 completes the improvements plan rev 4 quality program: coverage
finished across the orchestration layer (steps.py fully test-bound,
cli.py at 99%), the stdout/stderr/logging split made the documented
convention, the dead code the coverage rounds surfaced removed, and
the never-reachable maintenance-mode box fixed.
"""

__version__ = "3.2.0"
