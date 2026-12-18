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
v3.3.0 is the operations release: --cron for scheduled runs with a
changes-since-last-run report, --describe for in-tool documentation
rendered from the installed rules, --update as the explicit
admin-invoked upgrade path, and the maintenance-mode parser gap
fixed that the live lab-cluster test exposed.
v3.3.1 tolerates the '--describe --update' double-flag form: describe
documents, never acts.
v3.4.0 is the reviewability release: acceptance cases live in the
rule YAMLs (spec + evidence in one file, executed by a generic
harness, gate-enforced, rendered by --describe), the check inventory
docs are pinned against the rules, and the coverage last-mile round
closes at 91 percent with engine.py, executor.py, next_steps.py,
hana_status.py, and theme.py fully covered.
v3.5.0 is the engine-split release: the rules engine becomes eight
focused modules behind the unchanged RulesEngine facade with a
custom_check handler registry; SSH/SCP failure reasons are no longer
truncated in diagnostics.
v3.5.1 fixes two SOSreport discovery bugs: substring node matching
(hana1 took hana10's report) and an unvalidated etc/hostname pass.
v3.5.2 makes CHK_HANA_PROCESS_STATUS fail on stopped HANA processes,
CRITICAL on the primary site, WARNING (missing redundancy) on the
secondary.
v3.6.0 adds --try-rule and --dispatch-path for rule review and
development, splits lib/steps.py, and gives the interactive startup
the crm_mon cluster-name fallback.
v3.6.1 makes CHK_HANA_SR_DETAIL fail on a missing or non-active
replication status and stops the phantom cluster node 'with'.
v3.6.2 makes CHK_HANA_LANDSCAPE fail CRITICAL on a missing landscape
status.
v3.7.0 fixes the eleven five-pillar-review blockers.
v3.8.0 completes the review: one pcs_config parser and one
missing-command definition, the shared install-guide blocks, no
executor bypasses with a complete SAP_HC_RECORD corpus, guide text as
data files, the cli action table, and the E1 residue closed.
v3.8.1 loops the install prompt's rerun instead of recursing.
v3.9.0 implements the external full-repo audit: ERROR results move the
exit code, the cron path never blocks on a prompt, sudoers validation
is anchored to sidadm/SID, empty captures fail closed, a stopped
cluster is a verdict, multi-SID configs keep every resource, and the
PDF renders in embedded Unicode fonts.
v3.9.1 consolidates the sosreport collect helpers and lands the
audit's nice-to-have list (sorted globs, find_all group, site-name
filter, empty-expectations guard, standby counts as online).
v3.9.2 fixes two PDF layout collisions of the font migration: the
measured page header and the adaptive info_table label column.
v3.10.0 completes the five-pillar review's reviewability series:
eleven behavior-neutral decompositions and one-truth consolidations.
v3.10.1 closes the series' leftovers: one prompt_choice read for every
interactive prompt (M1.8), one sudoers builder for both HADR
architectures (M1.9), the M1.12 rule-of-three remainders (steps,
detection), the interactive choice tables, and the drift report's
duplicate-key guard. Cancelled prompts print one uniform note - the
only user-visible change.
v3.11.0 works through the 2026-12-17 re-review and the multi-cluster
work instruction: wrong-verdict, security and display fixes; single
cluster per run with a unique cluster_id (report filenames
{ts}_{cluster}_hc_{hash8}); the HANA System Replication status in the
YAML report and PDF, 'not determinable' where no source answers.
v3.12.0 is the extensibility release of the 2026-12-18 architecture
review: the rule loader enforces schema/rule.schema.json as its last
gate (a malformed rule is skipped with the schema's precise message,
gracefully degraded when jsonschema or the schema file is absent),
and the extending docs tell the truth again - the phantom `requires`
key is gone, the scope and operator tables are complete, and the
generic rendering of new checks is documented as the contract.
v3.13.0 closes the report-contract follow-up of the same review: each
result of the analysis YAML carries its rule's remediation hint, and
the PDF renders one generic recommendation box per FAILED check no
specific box covers - a check the renderer has never heard of (the
ERS/ASCS checks are next) appears in the Failed Checks section AND
the Recommendations, purely from the YAML, instead of being
contradicted by 'no critical issues found'.
"""

__version__ = "3.13.0"
