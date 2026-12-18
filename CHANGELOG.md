# Changelog

## v3.13.0 (2026-12-18)

Report-contract follow-up to the 2026-12-18 architecture review: the
analysis YAML carries the full result logic, and the PDF renders
purely from it - new checks (ERS/ASCS is the expected next wave)
appear automatically.

- The rule's `remediation` hint now travels into every result of the
  analysis YAML (`RuleDefinition.remediation`, mapped by the loader,
  serialized by the report step). The PDF never looks rules up: an
  offline re-render (`--report`) shows the same hints as the run.
- Generic recommendation fallback: the Recommendations section
  renders one box per FAILED check that no specific box covers -
  check_id, description, message and remediation all from the YAML.
  Previously a failed check the renderer had never heard of was
  contradicted by the closing 'No critical issues found. The cluster
  appears to be properly configured.' Checks with a specific box
  (STONITH, HANA install, clone config, no-failover, node status,
  resource status) are marked handled and do not get a second box.
- Proven end to end with a demo rule simulating an ASCS/ERS check
  (CHK_ASCS_ENQREP_DEMO, YAML-only): FAILED in the corpus replay,
  result YAML carries the remediation hint, the PDF shows the failed
  check, the 'Review CHK_ASCS_ENQREP_DEMO' box with the hint and the
  `sap-hc --describe` pointer - no renderer change, no contradiction.
- Six new behavior tests: unknown FAILED/PASSED checks render from
  the YAML, missing remediation degrades, specific boxes win over
  the generic fallback, the writer serializes remediation (and None
  for rules without one), and the loader maps the field.

## v3.12.0 (2026-12-18)

Architecture review 2026-12-18 (Wartbarkeit & Erweiterbarkeit of
v3.11.2) - the YAML-only extension contract is proven and hardened:

- F3 (behavior): the rule loader validates every candidate against
  `schema/rule.schema.json` as its LAST gate - after the incremental
  guards, so those keep their precise messages. A malformed rule
  (typo'd key, wrong shape, missing required field) is skipped with
  the schema's message at load time instead of surfacing as a generic
  runtime failure. Graceful degradation when jsonschema or the schema
  file is unavailable (a wheel install): validation skips silently,
  the incremental guards remain the defense. Proven live against an
  offline replay: `Skip CHK_TYPO_DEMO.yaml: schema-invalid at parser:
  'search_paterns' was unexpected` while the schema-valid neighbor
  rule ran through to the report. Three new behavior tests, including
  the ordering contract (incremental guards fire first) and the
  degradation path.
- F1 (docs): EXTENDING_HEALTH_CHECKS.md documented a `requires:` rule
  key that never existed and that the schema rejects
  (additionalProperties: false) - following the doc produced a
  schema-invalid rule. The section now points to the real
  conditional-execution mechanisms: dispatch phase ordering and gates.
- F2 (docs): the scope and operator tables were incomplete against
  the schema and rules/operators.py - scope `node` (a `per_node`
  alias, used by five shipped rules) and the operators `in_if_exists`
  and `gt_if_exists` are now listed, with the fail-closed semantics
  of gt/lt and the list-or-equal semantics of in/not_in noted.
- F4 (docs): the extension section now states the report contract
  explicitly - results, console summary, exit code, analysis YAML and
  PDF render every check generically; specialized report treatment
  (custom recommendations, custom rendering) is optional and exists
  only for a handful of established checks.

Full suite 1979 green (1976 + the three F3 tests); offline replay of
the s4_doc_clus corpus with a YAML-only demo rule (CHK_QUORUM_PROVIDER:
1 rule file + 1 dispatch line + 1 docs row) ran end to end into
summary, analysis YAML and PDF without a line of Python.

## v3.11.2 (2026-12-17)

- S-2 leftovers: three source-text tests became behavior tests
  (SSH probe warning at WARNING + `(False, None)`, validator passes
  topology into the package fix - scaleout vs scale-up, restart
  helper cleans temp files BEFORE execv); the two remaining source
  pins (no `os.execv` outside the helper, removed
  `no_input_specified` whitelist) are documented as intentional -
  they assert absence. Mutation-probed: guard deleted -> red.
- S-4: the wrong-arch hook fix text derives from the config matrix
  (new `expected_trace()`; `_render_hook_section()` is the single
  renderer shared with the missing-hook fix) - the A6 hand copy is
  gone. Output is byte-identical.
- S-6: tests for the previously untested core production paths -
  `run_step`'s phase loop (gate evaluation, rule lookup, result
  collection, post-phase hook), `post_pacemaker_phase1`'s state
  extraction, and `install_status._execute_check_cmd`'s ssh/local
  dispatch through the executor seam.
- S-1: `INSTALL_STEP_KEYS` exists once (install_checks); run_summary's
  hand copy is gone.
- S-3: the hadr_provider tests import via
  `sap_cluster_checks.lib.hadr_provider`; the `sap_cluster_checks/lib`
  entry left pyproject's pythonpath (no second top-level name, no
  double enum identities).
- S-10 debris: run_summary's leftover `if True:` and the unreachable
  `if not needs_install`; next_steps' duplicated line; cib_parser's
  double `mm_constraints`; ssh_discovery's orphaned comments moved to
  their constant; sosreport_ops' hand-rolled SSH probe closure (use
  `_probe_ssh`) and the second sudo spelling; install_guide's dead
  else branches; cli's always-empty `missing_recommended`; step_report
  uses `menu.pdf_filename` (the PDF naming scheme has one definition).
- S-5: the local check commands run through the executor - the
  `pcs -f` calls of CIBParser, ConfigExtractor's local `pcs config`
  and the sosreport tar extraction record into SAP_HC_RECORD corpora
  (M3's known gap) and get the central E2 stderr/timeout handling.
  Documented exceptions: `--update`/`check_for_updates` (cwd-bound
  installation probes, never check data) and the PDF viewer opener.
- S-9 (E1 residue): the silent swallows log with the offending value -
  cib_parser (selector regex, clone-max, DUPLICATE_PRIMARY_TIMEOUT),
  config_extractor, sections' garbage timestamp fallback,
  install_status's pcsd token count, detection's site_hosts_count;
  temp-file cleanup failure in utils; the drift report's report lookup
  failure logs at WARNING (it runs only in cron - debug was invisible).
  Truncated causes keep the TAIL (the reason comes last): the sos_cmd
  fallback log, sosreport_ops' SSH failure, --update's git/pip errors.
- S-8: the sidadm pattern exists once (hana_status.SIDADM_RE, was 3
  inline copies); the agent package keys live once
  (config_matrix.AGENT_PACKAGE_KEYS; phase_hooks and the hadr handler
  had hand-synced copies); pinned: every CheckStatus has a badge color.
- S-7 dead code: `cib_parser.find_cib` and `config_extractor.from_cib_file`
  (no production callers) are gone; the stale `.pyc` orphans in
  tests/unit are purged (none were left).
- S-11: the HADR validation consumes its own capture - the arch type
  comes from the capture's PACKAGES section (detect_arch_type) and the
  RHEL major from its RHEL section, with the other-check derivations
  as fallbacks. The check no longer skips when CHK_PACKAGE_CONSISTENCY
  did not run; the collected-but-never-read fields are gone.
- C13: several fence devices no longer overwrite each other's stonith
  fields - every device is kept under `stonith.devices`, the first
  owns the flat keys.
- C27: the PDF page header shows the ANALYSIS date (same derivation as
  the body's "Analysis Date" row, compact format for the narrow
  header cell) - a re-rendered PDF no longer claims a new date.
- N8 (follow-up review): `--report` and the standalone
  `python -m sap_cluster_checks.report_generator` default their output
  to the input YAML's directory (the results directory) with the
  writer's naming scheme - the PDF no longer lands in the current
  working directory. The analysis YAML now stores its `cluster_id`, so
  a re-render reproduces the `_hc_{hash8}` filename; YAMLs from older
  versions render with the plain cluster name.
- Docs restructure (REVIEW_CLAUDE_STATUS 2026-12-17): STATUS.md is gone
  (stale-prone release table and coverage history, an internal lab host
  in a public repo); the module map moved to docs/architecture.md with
  a new CI pin (every listed path must exist); agent guidance is
  AGENTS.md with CLAUDE.md as a one-line pointer; the project
  philosophy, the output-file naming rules and the flake guards moved
  into CONTRIBUTING.md; pyproject.toml's stale "planned module splits"
  comment and its broken CLAUDE.md philosophy reference are fixed.

## v3.11.1 (2026-12-17)

Patch release: the remaining findings of the 2026-12-17 re-review -
F-11, F-12, F-14..F-20, R-7..R-12 (every F and R finding of the
review is now closed), plus the sudoers alias anchor and behavior
tests for the surviving probes. Full suite 1959 green; live
hana-03/04 40/0/1/0. Release tags are signed (R-10 verifies them).


- R-10: `--update` refuses a tag whose signature fails verification
  before anything is merged or installed, warns on unsigned tags, and
  a FAILED `git status` blocks the update instead of counting as
  clean.
- F-14: `preflight_check` in `source_definitions` is legal (schema) -
  the engine read a knob the schema forbade.
- F-15: the schema requires non-empty `expectations` unless the rule
  is a detection check or uses a `custom_check` handler (if/then); the
  operator and custom_check enums are pinned against the code by a
  test.
- F-16: `--try-rule` runs the real loader on a scratch dir - rules the
  loader drops (unknown severity, empty expectations, unknown
  custom_check) are rejected with the loader's reasons; without the
  schema file (wheel install) this is the only guard.
- F-18: a missing STONITH device no longer overwrites the separately
  read `stonith-enabled` property (`stonith_configured` says the
  device is absent).
- F-20: `any_node` with all results SKIPPED/ERROR reports "could not
  check" instead of "Failed on all nodes".
- F-12: `--update` verifies the import reports the TARGET tag's version
  (read from the merged tree) - a stale or shadowing installation
  printed "Upgrade complete" with the old version.
- R-9: `build_scp_argv` validates both paths, and the host/user
  validation requires a plausible hostname (`valid_hostname`) -
  'host:1234' or 'user@host' in the host field no longer reaches ssh.
- R-12: an invalid regex in a rule's regex operator fails the
  expectation with a named reason instead of raising re.error in the
  worker.
- R-11: a list-shaped `last_run_status.yaml` degrades to an honest
  message instead of an AttributeError.
- F-17: a malformed dispatch manifest (step/phase/check as a scalar)
  reports a load_error instead of an AttributeError.
- F-11: the crm_node fallback in `discover_cluster_from_node` uses the
  shared pcs-status node pipeline again - it had drifted to a grep that
  matched the `cluster_name:` line (phantom node) and dropped Standby
  members.
- R-8: the remote-derived node list passes the S4 plausibility filter
  (it was the only list without it; the names become SSH targets for
  the sosreport fetch).
- R-7: reading untrusted sosreport files is capped (64 MiB) and the
  node name passes valid_hostname before it feeds the path join;
  empty-file semantics (F5) unchanged.

## v3.11.0 (2026-12-17)

Minor release: the 2026-12-17 re-review (C2) windows and the
multi-cluster work instruction. Behavior changes: report filenames,
`-C` resolution, cron exit 2 for several clusters without `-C`, the
removed "analyze all" option, and the System Replication section.
Full suite 1931 green; live hana-03/04 40/0/1/0.

Wrong-verdict window of the 2026-12-17 re-review (C2, v3.10.1):
F-1, F-2, F-3, F-13. Security hardening window: R-1, R-2, R-3, R-4,
R-5. Display/export window: F-4, F-5, F-6, F-7, F-19. Multi-cluster
work instruction (2026-12-17): single-cluster by
design with a unique cluster_id.

### Changed

- Single cluster per run, by design. Exactly one cluster is analyzed;
  several discovered clusters require an explicit choice:
  - one cluster found: analyzed directly, no prompt
  - `-C/--cluster <name-or-id>`: selects by cluster_id or by unique
    cluster_name; a name shared by several clusters aborts (exit 2)
    demanding the cluster_id
  - several clusters, interactive: explicit selection list showing
    cluster_name, cluster_id and nodes
  - several clusters, non-interactive (`--cron` or no TTY): abort
    with exit code 2 and the list of available cluster_ids - never a
    silent pick of the first cluster
  - an explicit `-s` directory without usable clusters is a clean
    error
- Every cluster has a unique `cluster_id` (`{cluster_name}-{hash8}`
  over the configured members). `cluster_access_config.yaml` is keyed
  by it; legacy name-keyed files are migrated on load.
- Same-named clusters (even with identical hostnames) are told apart
  by membership evidence, strongest first: the corosync authkey
  fingerprint (only a truncated SHA-256 - the key is never stored or
  printed), the normalized corosync.conf fingerprint, then name +
  nodelist. Archive grouping runs per archive directory, so
  same-named nodes of different clusters no longer collapse.
- Report filenames always carry the cluster name and the cluster_id:
  `{YYYYMMDD_HHMMSS}_{cluster}_hc_{hash8}.yaml` and
  `{YYYYMMDD}_health_check_report_{cluster}_{HHMM}_hc_{hash8}.pdf`.
- HANA System Replication status is always visible, stored in the
  analysis YAML (the single source of the PDF and of `--show-config`):
  replication status, topology, configured replication/operation mode,
  data source and a per-site table (Site, Role, Replication Mode,
  Operation Mode, HANA Instances - the old "Mode" column printed the
  operation mode). Source hierarchy: the database's own answer
  (CHK_HANA_SR_DETAIL / hdbnsutil) first; without it (typical for
  sosreport analysis) the HA/DR hook's srHook attributes and node site
  attributes in the CIB, labeled "cluster view - may lag the database".
  Values no source determined read "not determinable" instead of
  hiding the section or claiming "Database Running: No".
- `--show-config` shows the replication status and the site roles of
  the node headings from the cluster's newest analysis report (matched
  by cluster_id).

### Removed

- The "[a] Analyze all clusters together" selection option and the
  10-second auto-select timeout of the cluster selection prompt (a
  blind fallback). A future `--all` would be a thin loop over the
  single-cluster run.

### Fixed

- F-1: a sudo denial no longer reports "Cluster is NOT running" plus
  start advice on a running cluster. `systemctl is-active` keeps its
  natural exit code (the F6 `|| true` made sudo denials exit 0 with
  empty stdout, which parsed as both services inactive); the service
  probe now decides verdict vs undeterminable from the output itself -
  two valid systemctl state lines are a verdict, everything else
  (transport errors, sudo denials, noise) stays "could not check".
- F-2: "Analyze all clusters" + hostname-alias resolution wrote every
  cluster's nodes into the FIRST cluster's entry (and every node's
  live hardware with them). Superseded: the mode is removed (see
  Changed); the single analyzed cluster keeps its own members.
- F-3: an `error:`/`ERROR:` line in a captured pcs status or crm_mon
  output no longer reports "Cluster was NOT running when captured" for
  a cluster that was up - positive markers ("Cluster name:", "nodes
  configured") now decide before the generic error check.
- F-13: the resource-config fallback no longer parses the
  workstation's own cib.xml in SSH/sosreport mode, and the SBD gate no
  longer reads the workstation's /etc/sysconfig/sbd - both local-file
  fallbacks run only when a discovered node is local (the tool running
  on a cluster node).
- F-4: `--show-config` no longer calls every SAPHanaController
  cluster "Scale-Out" (ANGI scale-up clusters were mislabeled): the
  landscape follows THE clone-max rule, and discovery now stores the
  HANA clone-max from the Clone meta block; without it the display
  says "unknown". Node headings carry "(Primary/Secondary Site)" only
  from the SR topology, never from discovery order.
- F-8: CHK_CLONE_CONFIG (v1.3) reports a real clone misconfiguration
  with the rule's CRITICAL severity - it was a hardcoded WARNING, below
  the CRITICAL of the unreadable-data path.
- F-9: `--describe CHK_...` shows per-check gates (e.g.
  CHK_SBD_WATCHDOG: sbd_fencing_in_use), not only phase gates, and
  reports why a dispatch manifest failed to load.
- R-6: an implausible clone-max value in a sosreport drops that field
  with a warning instead of losing the whole configuration extraction.
- HADR sudoers (audit F3 leftover, follow-up review): a Cmnd_Alias
  form counts only when a sidadm NOPASSWD grant actually uses that
  alias - `Defaults!OTHER_CMDS !requiretty` plus an unrelated sidadm
  grant no longer validates as "requiretty disabled"; the hookHelper
  alias must name this SID (`--sid=<SID>`).
- `--report` without fpdf2 exits 2 with an install hint instead of a
  traceback.
- F-10: the report no longer names "hdbnsutil -sr_state" as the SR
  source when that query never answered (it was set unconditionally
  for cluster-managed HANA).
- F-5: menu `[d]` "Delete report files" deletes the analysis YAMLs and
  PDFs the writer produces - it globbed a legacy name the writer never
  writes and deleted nothing. Config snapshots and state files stay.
- F-6: the next-steps warning count uses the shared rule (WARNING and
  INFO findings), matching the PDF.
- F-7: the per-step listing counts WARNING/INFO findings as warnings,
  not as failures ("1 failed, 1 warning").
- F-19: the Ansible export writes the stored secondary_read value
  instead of forcing "true" when a secondary VIP exists; the delete
  count no longer includes failed deletions (failures are reported).
- R-1: archive validation rejects members whose path traverses a
  previously-seen symlink member (and hardlinks to a symlink member).
  A symlink chain ("a/b/l -> ../..", "a/b/l/s -> ../..",
  "a/b/l/s/pwn") was accepted by the validator - only GNU tar's
  deferred-symlink behaviour kept the file inside the extraction
  root. Plain symlinks without nested members stay allowed (real
  sosreports contain them).
- R-2: secret redaction covers dict keys, JSON members and XML
  nvpair attributes. A string value under a secret-shaped key
  ({"passwd": "s3cret"}) is replaced wholesale - only "passwd=x" text
  was masked before; '"passwd": "x"' and name="passwd" value="x"
  forms were invisible to the assignment regex. Non-string values
  under secret-shaped keys keep their type (hacluster_password is a
  bool in install status).
- R-3: the crm_report collector hostname (REPORT_TARGET/REPORT_MASTER,
  the last fallback for sos 4.x label-named archives) passes
  valid_hostname - a hostile archive can no longer smuggle an
  injection-shaped value into the saved config as a node key. An
  invalid REPORT_TARGET falls through to REPORT_MASTER.
- R-4: a search pattern that raises (invalid regex, say) no longer
  fails open. The parse error is logged, and every expectation on the
  errored key fails closed ("Could not parse '<key>': ...") instead of
  evaluating the None - not_exists/ne/not_in used to PASS vacuously.
  Plain missing data keeps its normal operator semantics.
- R-5: the loader skips rules whose custom_check name resolves to no
  registered handler (with a warning naming the registered handlers).
  Such rules used to load and pass vacuously at run time.

## v3.10.1 (2026-12-17)

Patch release: the last behavior-neutral consolidations of the
five-pillar review's one-truth program. No exit-code, output-format or
rule changes; cancelled prompts now print one uniform note (the only
user-visible difference). Every commit CI-green with the full suite
(1859 tests); the four-cluster sosreport corpus run verified the
`--all` hardware attribution on the final code.

### Changed

- One `prompt_choice()` read in lib/utils for every interactive prompt
  (M1.8): menus, run-summary install prompt, startup/usage-scan
  prompts, update confirm, config delete, sosreport collect filter -
  sixteen hand-synced try/except copies with four cancellation UXs
  became one helper; callers map None to their sentinel. The two
  select()-based reads (post-run menu, cluster-selection timeout menu)
  keep their own documented contracts.
- One `_common_sudoers()` builder for both HADR architectures (M1.9):
  the ANGI and legacy tables hand-synced byte-identical F3/F4-anchored
  regexes; the pinned example strings stay per-architecture.
- Interactive menus table-driven (M2): the three startup ladders share
  one handler set (mirrors menu.py's _MENU_HANDLERS); the usage-scan
  [d] branch became _delete_with_confirm, _best_startup_action and the
  shared _prompt_hosts.
- M1.12 remainders: one rule lookup and one gate-skip append in
  run_step; one glob_topology scale-out read in the detection handler.
- drift_report: duplicate (check_id, node) result keys log a warning
  naming the key (E1) instead of silently dropping entries;
  last-wins behavior unchanged and now test-pinned.

## v3.10.0 (2026-12-17)

Minor release: the reviewability series of the five-pillar review
(2026-12-16) is complete. Eleven behavior-neutral refactors - verbatim
moves and one-truth consolidations only; no exit-code, output or rule
changes. Every commit was CI-green with the full suite (1858 tests)
and a live run against hana-04 (40/0/1/0) before landing.

### Changed

- Decompositions: discover_all (five per-phase methods), run_check
  (per-scope strategies), show_config (merged the drifted SID/no-SID
  branches - the no-SID copy had silently lost three sections),
  finish_run (presentation helpers), discover_hana_info (four section
  parsers), install_status (three per-domain probes), the
  cluster-configuration PDF renderer, cib_parser.get_constraints,
  config_display/next_steps classification, the cli action table, and
  the install-guide step ladder (STEP_SECTIONS data table; the static
  guide text lives in guides/suggestions/*.txt since v3.8.0).
- One-truth consolidations: one pcs_config parser (VIP classification
  drift), one missing-essential-command definition (details
  ["missing_commands"] - the prose sniffers were dead), one shared
  install-guide block, one hostname plausibility filter, one glob
  reader and one SR-probe table (hadr/hana_status), one resource
  categorizer (config_extractor), expected_hooks(arch_type) as THE
  hook table (validator derives its wrong-arch lists), _capped_list
  for the PDF lists.
- Hardening along the way: no executor bypasses (ansible calls are
  validated and recorded into SAP_HC_RECORD), archive validation is
  bounded, sosreport extraction is atomic, the rerun loops instead of
  recursing, and the E1 residue is closed (every swallowed error keeps
  its reason).


## v3.9.2 (2026-12-16)

Patch release: two PDF layout fixes for the DejaVu font migration
(user reported against v3.9.1).

### Fixed

- The page header was laid out with fixed coordinates: the title (78mm
  in DejaVu Bold 10) ran into the cluster-name cell that started at a
  fixed x=70. The header is measured now - the cluster name sits in
  the gap between the title and the date, and a name that does not fit
  moves to the second header line (replacing the old len>20
  heuristic).
- 'Duplicate Primary Timeout:' (55mm) exceeded the fixed 50mm label
  column of info_table and collided with its value; long values (the
  Resource Agent string) clipped at the margin. The label column
  adapts to the table's longest label (capped at 60mm) and values wrap
  within the remaining width - this also closes the audit's deferred
  'info_table values never wrap' item. Both pinned by an end-to-end
  test that renders the real hana2 report YAML through the single
  YAML-to-PDF path.

## v3.9.1 (2026-12-16)

Patch release: finding 20 and the nice-to-have list of the external
audit (2026-12-16). No exit-code changes.

### Changed

- F20: the two sosreport collect workflows share one set of
  module-level helpers now (_sos_report_options, _probe_ssh,
  _run_sos_report, _fetch_archive) - the drifted copies were finding
  F7's direct cost ('sos report None' was one copy patched, the other
  missed). An unsanitizable cluster name labels 'unknown' in both
  entry points.
- find_all respects the pattern's group: setting (lenient: a match
  whose declared group is empty falls back to first-non-empty, keeping
  alternation patterns working).
- cluster_online counts standby nodes as online - a healthy cluster
  with one standby showed '[--] All nodes online' and suppressed the
  stonith suggestions.
- --update warns when run as root (pip build hooks from the fetched
  tree run with root privileges).
- Site-name extraction keeps legitimate long names (the old 20-char
  cap dropped them) and filters key=value attribute tokens explicitly.

### Fixed

- Sorted glob picks in the sosreport readers: a deterministic choice
  between archive snapshots instead of filesystem order.
- The loader skips rules with empty expectations (vacuously PASS)
  unless they are type: detection or custom_check.

### Removed

- Dead code: cli.py's ESSENTIAL_COMMANDS duplicate, the never-read
  missing_packages/version_diffs accumulators in all_nodes_equal, the
  _parse_sr_topology one-line wrapper. Kept deliberately: the any_node
  scope (documented extension seam) and
  ConfigExtractor.from_running_cluster(host=None) (pinned by a test).

## v3.9.0 (2026-12-16)

Minor release: the external full-repo audit (2026-12-16) is fully
implemented - all eleven must-fix and all nine should-fix findings.
One exit-code change, documented below; PDFs render in embedded
Unicode fonts now.

### Changed

- F1: ERROR results affect the exit code. An ERROR-only run (SSH
  access revoked mid-run) printed "CLUSTER IS HEALTHY" and exited 0 -
  a blind run was indistinguishable from a healthy one in cron. A
  "CHECK RESULTS COULD NOT BE COLLECTED" box replaces the healthy
  banner and the run exits 1 with an explicit message (user decision
  2026-12-16: no dedicated exit code).
- F17: PDFs render in embedded Unicode fonts (DejaVu Sans regular/
  bold/oblique, Liberation Mono for the evidence blocks; the
  permissive licenses ship in report/fonts/). One em-dash, typographic
  quote or localized pcs message used to raise
  FPDFUnicodeEncodingException at the very end of a run and throw away
  the whole report. The wheel grows to 1.6 MB; the PDFs stay small
  (fpdf2 embeds only the used glyphs). The documentation references
  wrap within the page now (DejaVu is wider than the former core
  font; the fixed single-line cells clipped the long URLs).

### Fixed

- F2: --cron never reaches the end-of-run install prompt (it blocked
  on stdin; the CLI cron guard only covered the interactive startup).
  The "installation needed" exit contract stays 2.
- F3/F4: the HADR sudoers validation is anchored to the sidadm and the
  cluster's SID. Unanchored patterns matched any user and any SID -
  deleting every sidadm line from a captured sudoers still validated
  clean (always-PASS exactly on the broken configs the check exists to
  catch), while the exact 'ALL=(ALL)' requirement CRITICIZED the valid
  'ALL=(root)' style. A Cmnd_Alias alone is not a permission anymore;
  it needs a sidadm grant line.
- F5: an existing-but-empty capture file is a truncated capture, not
  data - the chain handed "" to the parser and every absence check
  passed vacuously. Empty reads fall through to the "Data not available
  in SOSreport" skip.
- F6: a fully stopped cluster is a verdict ("Cluster is NOT running"),
  not "could not determine" - systemctl is-active exits non-zero when
  no unit is active, which looked like a transport failure.
- F7: a cluster name that sanitizes to empty no longer runs
  'sos report None' cluster-wide.
- F8: multi-SID clusters keep every SAPHana resource
  (sap_hana['resources'] keyed by resource name); the flat
  SID/InstanceNumber/AUTOMATED_REGISTER fields describe the FIRST
  controller instead of being silently overwritten by the last.
- F9: the pcs -f cib.xml transform rewrites every matching subcommand
  of a pipeline, not just the first - 'pcs stonith config' no longer
  produces a false "No STONITH/fencing resources configured" on
  stopped clusters.
- F10: a failed preflight probe is a transport failure, not a missing
  command - an unreachable node produces the truthful ERROR instead of
  SKIPPED "Commands not found".
- F11: "Analyze all clusters" merges each cluster's own first sosreport
  into its own entry (cross-cluster contamination possible before).
- F13: cluster_retry_if can no longer park a FAILED verdict that a
  later node's PASSED silently replaces.
- F14: a 0-byte or corrupt config degrades to an honest message in
  fetch_sosreports, export_ansible_vars and the -F path.
- F15: the hardlink escape check resolves against the extraction root
  (tar semantics) - '../evil' hardlink targets no longer pass.
- F16: reset_run_state clears the report paths; a rerun that aborts
  before the report step no longer serves run 1's report as current.
- F18: the demo report counts its two warning findings as warnings
  (was "Failed: 2" over an empty Failed Checks section), and an
  unprobed installation no longer produces "installation complete".
- F19: write_protected refuses to write through symlinks (O_NOFOLLOW).
- F12: the default-location inventory test no longer reads the
  operator's real ~/.ansible.cfg.

## v3.8.1 (2026-12-16)

Patch release: the install prompt's rerun loops inside run_all_checks
instead of recursing (run_all_checks -> finish_run -> run_all_checks
burned a stack frame per monitor-loop rerun). No behavior change: each
iteration is a full run with reset state, exactly like the recursion.


## v3.8.0 (2026-12-16)

Minor release: the one-truth consolidations, the executor/recording
closure and the first M2 decompositions of the five-pillar review
(2026-12-16). Exit codes are unchanged; --describe output, drift-report
skip notices and the update-check placement changed.

### Changed

- M2: cli.main() lost its 325-line inline parser (moved verbatim into
  _build_parser) and three dead branches: a tautological nested
  'if skip_steps' inside 'if skip_steps', a package probe recommending
  PyYAML (a hard dependency - cannot be missing) and paramiko (never
  imported by the tool), and getattr defaults on attributes the parser
  always sets. installation.py's guide text moved to data files (939 ->
  413 lines; see below for the full list of M2 items shipped so far).
- M3: the four direct subprocess calls in access discovery
  (ansible-inventory, hostname, ansible machine-id, ansible ping) go
  through the executor now: config-sourced hosts and inventory paths
  are validated like SSH targets, failures keep the stderr reason, and
  every call is recorded. run_ansible gained module= (ping) and
  inventory= parameters; run_local keeps stderr on failure. ansible
  calls now land in the SAP_HC_RECORD corpus (they were never recorded;
  the replay harness gained make_ansible_replayer/make_local_replayer).
  pcs's stderr is kept when it rejects a malformed CIB; sosreport
  creation errors keep the tail of the output (the reason comes last).

### Fixed

- M1.3: the SOSreport cluster-config path kept its own pcs_config text
  parser next to ConfigExtractor, and the VIP classifications had
  drifted: a resource named rsc_vip_<SID>_<INST>_primary (the real
  primary VIP name) produced no virtual_ip at all in the SOSreport
  path. One parser (ConfigExtractor, C30 rules) now; positional
  "second VIP is secondary" is gone.
- M1.4: "which essential commands are missing" existed as four prose
  sniffers - all four looked for "command 'X' not found", which never
  matched the actual message text, so the branch was dead. The engine
  now records details["missing_commands"] on the skipped result and
  run_summary/next_steps/--suggest share one definition (structured
  first, prose only as fallback for old recordings). The
  needs-install path for missing essential commands works again.
- M1.5: the install guides kept two copies of the command snippets and
  they had drifted: promoted-max=1 and the symmetrical=false order
  constraint existed only in the dynamic guide. One canonical block
  (lib/guide_blocks.py) is printed by both entry points now.

## v3.7.0 (2026-12-16)

Minor release: the eleven blockers of the five-pillar review
(2026-12-16), the one-truth consolidations, and schema/input hardening.
Exit codes are unchanged; several messages and the cron drift report
changed.

### Fixed

- B1: a transport failure (SSH timeout, auth error) during cluster
  service discovery is reported as "could not check", no longer as
  "Cluster is NOT running" with start advice for a healthy cluster.
- B2: the report's cluster-type fallback used its own clone-max rule
  (> 2 instead of >= 4), so clone_max 3 was Scale-Up in the check and
  Scale-Out in the report. One shared rule now (detection.py).
- B8: in install-status, method "sosreport" without a sosreport for
  that node no longer falls through to the live probe chain - which
  parsed an error message as rpm output and advised reinstalling a
  healthy cluster. The status stays undeterminable; unknown probe
  methods return empty output.
- B9: the repository fallback probe matched "Red Ha t" in every repo
  name (bare 'ha' grep alternative) - repos falsely enabled on any
  RHEL, exactly on unregistered systems.
- B10: package detection from installed-rpms counted
  pacemaker-libs-* as pacemaker installed; a digit must follow the
  dash now (the live rpm -q path was always exact).
- B3: a corrupt or unreadable pcs_config from an untrusted sosreport
  no longer kills the whole run during report assembly (after all
  checks had already run); the extractor degrades to a logged warning.
  All four ConfigExtractor constructors log the source and reason.
  A run-level unexpected error prints a readable message instead of a
  bare traceback.
- B4: a failed pip reinstall during --update no longer prints
  "Upgrade complete" and exits 0; the version verification also runs
  outside the source tree now, so it can actually catch it.
- B5: sosreport archive validation is bounded (100k members, 20 GiB
  uncompressed) - a crafted archive could previously hang the run
  forever while the discovery fan-out waited.
- B6: sosreport extraction is atomic (staging directory + rename): an
  interrupted extraction (timeout, Ctrl-C, full disk) can no longer
  leave a partial directory that later runs treat as a complete
  sosreport. The extraction timeout message includes the reason now.
- B7: the interactive 'i' choice with zero inventory and zero hosts
  files degrades to a message instead of an IndexError crash.
- Schema/docs/validation drift (M5): any_node added to the scope enum
  (it was implemented and documented but rejected by validation); the
  "group" default description corrected (0, not 1); an unknown severity
  (e.g. WARNNIG) is skipped with a warning at load time instead of a
  KeyError in a worker thread; contains/regex with a scalar value fail
  the expectation instead of raising; hosts-file entries and sosreport
  corosync node names pass the hostname plausibility filter; the custom
  PDF name is clamped into the config directory; the update notice in
  the install guide says sap-hc --update (the command that exists).
- Open question 1 confirmed and fixed: in --all mode, live hardware
  from nodes of all clusters was stored under the FIRST cluster's
  entry; each cluster now gets its own members' hardware.
- One shared "failed" definition everywhere (M1.1): the engine
  summary and the report-data summary now delegate to
  run_summary.summarize_check_results instead of keeping near-copies
  (the report-data copy counted warning findings as failures and
  missed FAILED+INFO).
- One shared YAML-to-RuleDefinition mapping (M1.6) for the loader and
  --try-rule.
- B11: the end-of-run message no longer contradicts the printed
  summary: a warnings-only run prints "No failed checks, but N warning
  finding(s)" instead of "Some health checks FAILED" next to
  "FAILED: 0". The exit policy stays "any finding -> 1" (pinned:
  maintenance mode must fail scripting). The cron drift report splits
  NEW WARNINGS from NEW FAILURES (shared 'failed' definition).

## v3.6.2 (2026-12-16)

Patch release: CHK_HANA_LANDSCAPE no longer passes on empty output.

### Fixed

- CHK_HANA_LANDSCAPE passed on empty output (review finding A6). The
  rule (v2.0, now CRITICAL) treats a missing landscape status - no
  'overall host status' line and not a non-HANA node - as CRITICAL
  (maintainer decision). A status other than ok stays a WARNING; with
  HANA down the script still reports the offline landscape, so that
  case stays a WARNING too. optional removed (it downgraded every
  CRITICAL).

## v3.6.1 (2026-12-16)

Patch release: review follow-ups - CHK_HANA_SR_DETAIL can fail again,
and node discovery no longer invents a node named 'with'.

### Changed

- A broken check dispatch manifest is reported with its reason (YAML
  syntax error with line and column, empty file, wrong shape) instead
  of always "not found" (review finding R1).
- A failing --record file is warned about once instead of silently
  producing an incomplete recording (X1); unreadable clone-max/node
  counts in the cluster type detection are logged before defaulting
  to Scale-Up (R2).
- CHK_MAJORITY_MAKER and CHK_HANA_LANDSCAPE carry failing acceptance
  cases (A2, A3); both rules already behaved correctly.

### Fixed

- Phantom cluster node 'with': when `crm_node -l` failed, the
  `pcs status nodes` fallback split every line into words, and
  "Standby with resource(s) running:" added a node named 'with' (seen
  live: checks SKIPPED on node 'with'). Only the names after a status
  label are read now.

- CHK_HANA_SR_DETAIL could never fail (review finding A1): match_mode
  any plus an always-passing info expectation passed
  'ReplicationStatus : ERROR' and empty output, optional: true
  downgraded anyway, and the status regex only knew the sosreport
  format - the live primary's 'overall system replication status'
  line was never read. The rule (v2.0, now CRITICAL) treats a missing
  or non-active replication status as CRITICAL (maintainer decision):
  - primary: the overall status must be ACTIVE
  - sosreport: ReplicationStatus must be Active
  - positively identified secondary (hdbnsutil mode sync/syncmem/
    async): no status by design, passes - the primary judges the pair
  - neither a status nor a secondary role (HANA down on the primary,
    empty output): CRITICAL, fail closed

## v3.6.0 (2026-12-15)

Minor release: review and rule-development tooling, a module split of
the step orchestration, and coverage round 6.

### Added

- `--try-rule <rule.yaml> [--rule-input <file|->]`: run one rule file
  (also an edited copy anywhere) through the real engine offline - its
  acceptance cases, or captured command output. The CI acceptance
  harness uses the same evaluation and case comparison.
- `--dispatch-path <yaml>`: use a copy of the check dispatch manifest
  for a run or for `--describe`.

### Changed

- The interactive startup reads cluster names with the same
  implementation as the access discovery, including the crm_mon
  fallback it lacked (a node whose name only crm_mon carried was
  grouped as unknown).
- lib/steps.py split into steps (orchestration), phase_hooks,
  step_report and run_summary; code moved verbatim, the pipeline API
  stays importable from lib.steps.
- Rules engine tests are named after their modules
  (test_rules_<module>*.py) and declare MODULE_UNDER_TEST; a test keeps
  the map complete.
- Coverage 93 -> 97 percent; dead code removed on the way (four unused
  report-model methods, an import fallback for a hard dependency,
  unreachable returns). The access discovery thread pool no longer
  shadows the executor module.

## v3.5.2 (2026-12-15)

Patch release: CHK_HANA_PROCESS_STATUS now fails on a stopped HANA
process, judged by the node's system replication site role.

### Fixed

- CHK_HANA_PROCESS_STATUS could never fail: match_mode any plus two
  always-passing info expectations let a stopped (GRAY) hdbdaemon
  pass, and optional: true downgraded any CRITICAL anyway (user
  report). The rule (v2.0) now judges failed/stopped processes by the
  node's site role, read from global.ini [system_replication] mode:
  - primary site: CRITICAL - the database service is affected
  - secondary site: WARNING - the primary still serves, but the
    replication redundancy is missing (no failover target); the
    administration should check the secondary
  - role undeterminable (sosreport analysis, older recordings):
    CRITICAL - downgraded only on positive secondary evidence
  Processes in transition (YELLOW), a failed GetProcessList, and an
  empty process list are WARNINGs; non-hdb processes such as
  localsecurestore are covered; majority makers pass and standby
  nodes stay skipped. Rule severity is now CRITICAL. Verified live:
  the primary reports site mode primary, the secondary sync

## v3.5.1 (2026-12-15)

Patch release: two SOSreport discovery bugs, both found while
covering the module (access/sosreport_discovery.py 87 to 98 percent).

### Fixed

- Cluster-node matching across SOSreports compared names by
  substring: corosync node 'hana1' took the SOSreport of 'hana10',
  so the wrong node's data was analyzed. The intended short-name vs
  FQDN match ('hana-04' vs 'hana-04.example.com') now compares the
  first DNS label - the same class fixed earlier in the engine's
  directory resolver (review round 2, C7/A3)
- The second discovery pass over extracted directories without the
  'sosreport-' prefix read etc/hostname raw: it bypassed the
  hostname plausibility check (review round 2, S4), so remote-
  controlled content became a config key unvalidated, and an
  unreadable etc/hostname aborted the whole discovery. It now uses
  the shared validating resolver
- Debug messages: the cluster-name readers logged copy-pasted
  messages ('brokering seed-host hostname failed', 'hostname alias
  probe failed') for corosync.conf, pcs status, and crm_mon read
  failures; each now names its source. A silent 'except: pass' in
  cluster matching now logs like every other read-failure path

## v3.5.0 (2026-12-15)

The engine-split release: the 2261-line rules engine becomes eight
focused modules behind the unchanged RulesEngine facade, so a
mechanism change is reviewed in a 150-580 line module instead of a
monolith. Behavior is unchanged - proven by the full suite on every
split commit and a live before/after run against the lab cluster
(41/41 check results identical). 1555 tests at v3.4.0, 1579 now.

### Changed

- Rules engine split along the YAML layers (reviewability design,
  Phase 2): rules/models.py (data model, re-exported by engine.py),
  rules/loader.py (rule loading), rules/sosreport.py (archive
  resolution, readers, the sos_path -> sos_cmd -> alternates collect
  chain), rules/execution.py (preflight, command execution, parsing,
  expectation evaluation, the per-node run with live-to-archive
  fallback), rules/scopes.py (run_check scope aggregation), and
  rules/handlers/ (custom_check registry: detection, clone_max, hadr).
  engine.py keeps the facade and core run state at 335 lines; every
  module is fully covered. Importers of rules.engine are unaffected
- custom_check dispatch goes through a handler registry instead of an
  if-chain: a new mechanism is a new handler module plus a registry
  entry plus the schema enum - the execution path stays untouched

### Fixed

- SSH and SCP failure reasons are no longer truncated: with --debug,
  the SSH access probe logged the failure output cut to 60
  characters - hiding the exact reason (Permission denied, ProxyJump
  errors) precisely when the user asked to see it. The -F fetch
  workflow cut the SCP failure reason in its per-node status line the
  same way. Both now carry the full text (user report)
- A dead ImportError guard around an in-package import in the
  cluster config extraction is removed

### Tests

- Coverage round 5: report/sections.py 85 to 96 percent (unhealthy-
  cluster render branches), lib/cluster_config.py 85 to 100 (source
  selection per node), lib/install_status.py 85 to 98 (installed-rpms,
  systemctl, unreadable archive files, live probe branches). Total
  coverage 91 to 93 percent

## v3.4.0 (2026-12-15)

The reviewability release: every health check carries its own
acceptance cases inside its rule YAML, so a review reads one file -
specification and evidence together - and CI proves the binding
through a generic harness. The coverage last-mile round underneath
closes at 91 percent with five modules at 100. 1329 tests at
v3.3.1, 1555 now.

### Added

- Acceptance cases in the rule YAMLs: an optional `acceptance`
  section per rule (schema-validated), each case with inline
  `input` or an `input_file` reference and expected status,
  severity, parsed subset, and message substrings. All 31 rules
  carry 75 cases; inputs are real captured outputs from the three
  replay corpora (large captures as fixture files under
  tests/rules/fixtures/<CHECK_ID>/). tests/rules/test_acceptance.py
  executes every case through the real loader, parser, and
  validation logic with a stubbed executor. The acceptance gate is
  active: an enabled rule without cases fails CI (reviewability design)
- `sap-hc --describe <CHECK_ID>` renders the acceptance cases with
  their expected outcomes, so specification and evidence are
  visible by running the tool itself - no repository access needed
  to review a rule
- Documentation truth pins: the check inventory table in
  docs/EXTENDING_HEALTH_CHECKS.md (which listed 22 of 31 checks
  with stale descriptions) is pinned in CI against the rule YAMLs -
  count, severities, and descriptions
- STATUS.md: the CI-pinned orientation file for AI tools and
  contributors (architecture map, conventions, coverage backlog)
- AI attribution policy (CONTRIBUTING.md): AI-assisted work carries
  an `Assisted-by: <tool>` trailer instead of Co-Authored-By -
  provenance without authorship claims

### Fixed

- The report generator's standalone epilog documented
  'python report_generator.py', which breaks on the module's
  relative imports. The working invocation is
  'python -m sap_cluster_checks.report_generator'; the __main__
  block moved into a testable main(argv=None) and a subprocess
  smoke test pins the invocation
- executor.is_secret_key crashed with AttributeError on non-string
  keys: key.strip() failed before the except TypeError written for
  it could fire. An isinstance guard makes the contract honest:
  non-strings are never secret keys
- Coverage round 4 closes the documented last-mile list:
  rules/engine.py, executor.py, lib/next_steps.py,
  lib/hana_status.py, and report/theme.py at 100 percent,
  report_generator.py at 99 (only its __main__ guard, like cli.py).
  Total coverage 88 to 91 percent with 146 tests added: sosreport
  read/run edges and the collect chain, scope dispatch (cluster
  retry, any_node, all_nodes_equal mismatch categorization), HADR
  guard branches and the findings summary, rule loading edges, the
  recording mode, ssh/scp/ansible error boundaries, real-render
  theme tests asserting on extracted PDF text, and scenario advice
  branches

### CI

- The coverage job installs poppler-utils so it runs the identical
  suite as the test matrix (the theme render tests extract text
  with pdftotext; without it the jobs silently diverged)

## v3.3.1 (2026-12-14)

Patch release: the '--describe --update' double-flag form is
tolerated instead of running the upgrade action.

### Fixed

- '--describe --update' (reached for when the intended command was
  'sap-hc --describe update') ran the --update ACTION: the update
  dispatch sits earlier in main(), so the fetch happened, describe
  never printed, and the user saw 'Already at the release' where
  documentation was expected. --describe is read-only, so it now
  wins: given both flags, --update folds into describe's 'update'
  topic, the upgrade action never runs, and a two-line notice
  teaches the canonical action form. The --update 'Already at'
  messages now also point at 'sap-hc --describe update' so the
  action/documentation distinction is visible where the confusion
  surfaces. Verified live on a deployment host (upgraded to this
  state with 'sap-hc --update main')

## v3.3.0 (2026-12-14)

The operations release: scheduled non-interactive runs with a
changes-since-last-run report, in-tool documentation that can never
drift from the installed version, an explicit admin-invoked upgrade
path, and two long-hidden behavior bugs fixed (one surfaced live on
the lab cluster). 1145 tests at v3.1.0, 1325 now.

### Added

- `--cron`: non-interactive scheduled runs for cron jobs and systemd
  timers - no menu, no PDF viewer, no update check, never prompts
  (nodes required on the command line; a bare `--cron` refuses with
  exit 2 instead of hanging a cron job). After the run it prints a
  changes-since-last-run report against the previous analysis YAML:
  NEW FAILURES, RESOLVED, NEW CHECKS (what a manually applied tool
  update added), REMOVED CHECKS. Exit codes stay 0/1/2 for
  monitoring wrappers. Updates are manual by design and documented
  as such - the tool never updates itself, fetches nothing from the
  network during a run, and requires no GitHub access
- `--describe`: in-tool documentation rendered from the installed
  rule YAMLs at runtime (pacemaker-style), so it can never drift
  from the installed version and works fully offline on the cluster
  node. No argument lists all 31 checks grouped by step;
  `--describe CHK_<NAME>` documents one check in full detail
  (commands, validation expectations, remediation); topics: cron,
  sosreports (incl. -F/-R) and update. Rules gain an optional
  `remediation` field (schema updated, 28 short fix hints)
- `--update`: the explicitly admin-invoked upgrade for git
  deployments - the one code path that changes the deployment, never
  automatic, never during a health check run. Fast-forwards to the
  newest release tag (or main when asked), refuses dirty trees and
  diverged history, shows the version delta with a breaking-change
  hint on major jumps, asks for confirmation (--yes for scripted
  use), reinstalls the package when pip-installed (REQUIRED across
  the v2/v3 boundary: v3.0.0 dropped the 'tool' import namespace and
  the old console script dies without regeneration), and verifies
  the new version. Not a git deployment prints the pipx/wheel
  guidance. The passive update check now points at sap-hc --update

### Fixed

- CHK_MAINTENANCE_MODE never failed on live clusters in maintenance
  mode: crm_attribute --query emits 'scope=crm_config
  name=maintenance-mode value=true' but the parser regex only
  matched 'maintenance-mode=true' and 'maintenance-mode: true'
  shapes. Consequently the finding-7 maintenance box (which triggers
  on a FAILED maintenance result) was live-unreachable; only the
  CHK_SETUP_VALIDATION variant fired. The regex now matches both
  shapes (verified against a live recording; maintenance-mode=false
  still matches nothing), and the box gained the
  'pcs property set maintenance-mode=false' hint. The recorded
  corpus lands as a fixture with a full replay test pinning the
  chain offline
- last_run_status.yaml is now written on healthy runs too: the
  healthy early-exit happened before the status write, so --suggest
  auto claimed 'No previous run found' right after a fully
  successful check. The write moved before the banner block; every
  completed run records its step statuses

### Changed

- README and blogs condensed, all documentation English: README
  489 to 180 lines with a compact option table and exactly four
  examples (healthy cluster, a run stopping half-way on a missing
  constraint, the matching --suggest output, the --cron crontab
  entry); the three blogs to ~70 lines each with current numbers
  (they claimed '22 checks' and 'Python 3.6+' against the actual 31
  checks and 3.9+). Detailed sections moved to
  docs/advanced_usage.md; the README wheel example now points at the
  current release and both the SECURITY.md table and the wheel URL
  are CI-pinned against version.py (the previous evergreen URL
  404'd - GitHub needs the exact asset filename)

## v3.2.0 (2026-12-14)

The improvements plan rev 4, complete: the coverage program finished
(82% -> 88%, the orchestration layer fully test-bound for the first
time), the stdout/stderr/logging split finished and documented as a
contribution convention, and the dead code the coverage rounds
surfaced removed - including one display bug that had been hiding in
an unreachable branch since its introduction.

### Fixed

- The cluster-wide maintenance-mode box (finding 7) finally prints:
  it sat in the all-checks-passed branch, but its trigger - a FAILED
  CHK_MAINTENANCE_MODE result - always routed into the failures
  branch first, so a cluster in maintenance mode showed the plain
  "Some health checks FAILED" line instead of the dedicated box. The
  detection now runs in the failures branch (before the
  CHK_SETUP_VALIDATION maintenance variant); co-occurring failures
  still list and the exit code stays 1, so scripting contracts are
  unchanged
- Temp hosts files are deleted at the exit points that return
  normally: main()'s cleanup closure guarded a variable that was
  never set (the E4 registration in write_temp_hosts_file is the real
  mechanism), so the exit paths now call the real cleanup_temp_files
  instead of a no-op

### Changed

- Diagnostics route through the logging module: every debug-gated
  [DEBUG] print and every operational stderr print (17 sites across
  discover_access, install_status, steps, cli, sosreport_ops and
  executor) now uses the module logger with lazy %-formatting - one
  verbosity knob (-v INFO, -vv/--debug DEBUG), timestamps on stderr,
  and the stdout report flow stays free of diagnostics. CLI
  validation errors ("last run status file is corrupt - rerun a
  health check first") intentionally stay plain stderr prints: they
  are command-line UX with instructions for the user, not
  diagnostics
- CONTRIBUTING.md documents the three-stream convention ("Output
  streams and logging"): stdout for the report flow, stderr via
  logging for diagnostics, plain stderr for CLI validation errors -
  new contributions get a rule instead of folklore, and debug-print
  gates are explicitly banned in favor of the log level
- The unreachable has_skipped tail of run_all_checks was pruned: a
  run with SKIPPED results and no failures exits at the healthy box
  before the tail, and its message still claimed skips meant
  "commands not available" (skips have been gate-based for a long
  time; step 5 lists them with their real reasons)

### Quality and CI

- Coverage 82% -> 88%, tests 1145 -> 1277. The coverage rounds drove
  the previously untested orchestration surface through cli.main()
  and stub-driven step flows: cli.py 59% -> 99% (every quick-exit
  action, the -u result dispatch, fetch/collect flows, interactive
  startup, the run tail), steps.py 72% -> 100% (phase-gate skips,
  standby formats, SOSreport alternates, the needs_install
  interactive flow, final-status logic), install_status 68% -> 83%,
  the PDF renderer sections 52% -> 75%, config_display 24% -> 93%,
  menu 47% -> 76%, archive_safety -> 100%
- The standalone discovery CLI (python -m
  sap_cluster_checks.access.discover_access) is kept and now pinned
  by smoke tests: --show-config, --delete-config, and a full corpus
  replay through the standalone entry
- The Lint gate is green again and the CI ruff version pinned (the
  gate was red against README code-block drift); SECURITY.md's
  supported-versions table and the README release link are CI-pinned
  against version drift, and Dependabot security fixes enabled

## v3.1.0 (2026-12-11)

The Review Round 2 program, complete: every correctness finding fixed
test-first with negative-path pins, the full security and
error-visibility backlog closed, live-run performance roughly halved
in wall time, and the architecture extended with the SAP workload seam
(the ASCS/ERS direction: sap_hana clusters, sap_app application
clusters, cost-optimized mixed clusters).

### Added

- Optional per-rule data-collection timeout (review round 2, P5):
  source_definitions may carry `timeout: <seconds>` (1-600) to bound
  the rule's whole SSH session / local command instead of the global
  CMD_TIMEOUT (15s) - long-running collectors (hdbnsutil on large
  landscapes, rpm -qa) can opt out of arbitrary cutoffs. Rules without
  the key keep the 15s default; schema updated in the same change

### Security

- The interactive sosreport collection (`-R`, create_and_fetch_
  sosreports) now sanitizes the cluster name before passing it as
  `sos report --label=`, closing the last remote-root-shell
  interpolation. The cluster name is parsed from output the remote
  node controls (`CLUSTER_NAME=` from its own crm_attribute/pcs/
  corosync.conf); previously one compromised node could smuggle shell
  payload that executed as root on every cluster node during
  collection. The same sanitizer is now shared with create_sosreports
  (review round 2, S1)

### Fixed

- A failed `hdbnsutil -sr_state` query no longer crashes the SAP
  phase with a TypeError when HANA runs unmanaged: sr_info stayed
  None and slicing it raised; the check now reports an empty
  replication-info field (review round 2, C4)
- CHK_CLUSTER_READY no longer FAILS on every offline (sosreport)
  analysis: the pacemaker-age marker is emitted only by the live
  command, and the strict gt operator failed closed on the absent
  value. A new gt_if_exists operator passes when the key cannot be
  parsed while keeping the full check when the value is present
  (review round 2, C6). Rule schema updated in the same change
- The menu key `p` works as save-PDF-and-quit again: it was shadowed
  by the custom-filename option alias `("5", "p")` and dead since the
  finding-29 rework, which also sent the 20-second auto-save into the
  filename prompt (review round 2, C12)
- Constraint parsing in both ConfigExtractor (the pcs_config text
  path) and CIBParser accepts the modern pcs spellings: pcs 0.11+
  prints `Order Constraints:` where pcs <= 0.10 printed `Ordering
  Constraints:`, and RHEL 10 `pcs config` follows the constraints with
  `Alerts:`, `Resources Defaults:`, `Operations Defaults:` and
  `Cluster Properties:` sections. Previously order constraints - and,
  on modern output, everything after the colocation section including
  the cluster properties - leaked into the colocation list
  (review round 2, C1)
- Majority-maker detection in ConfigExtractor now handles the real
  selector forms: 16-char truncated ANGI resource names
  (rsc_SAPHanaCon_*, matching CIBParser's semantics via the new shared
  pcs_selector_covers helper) and regex patterns like
  `.*SAPHana.*`. The documented `constraints.majority_maker` field
  (only set for Scale-Out, clone-max >= 4) is now actually set, and
  clone-max itself is finally extracted from real pcs config: every
  pcs layout prints the clone's Meta Attributes block before the
  enclosed Resource line that identifies the agent type, so the
  previous eager type lookup always missed (found verifying against
  real TDC scale-out sosreports, review round 2, C2)
- Resource-level `Meta Attributes:` blocks no longer extend the
  instance-attribute section: the meta header contains the substring
  `Attributes:` and was caught by the generic branch first, so meta
  values like `priority=100` or `target-role=Stopped` leaked into
  instance attributes. Meta attributes are captured into their own
  `meta_attributes` field now (review round 2, C37)
- The sosreport install-status check parses `Offline:` again like the
  live path does (bracket and Node List forms); previously a cluster
  with offline nodes was reported as `all nodes online`
  (review round 2, C3)
- CIBParser works against real (unmocked) pcs invocations again:
  subprocess.run forbids combining capture_output=True with
  stderr=subprocess.DEVNULL, so every real call raised ValueError and
  returned failure - the whole CIB-based constraint discovery was
  silently dead; mocked unit tests never execute the real call
  (found verifying the C1 fix against real TDC sosreports; an
  integration test now pins a real pcs render)
- Node-to-sosreport-directory resolution is shared and token-boundary
  matched: the three drifting copies in RulesEngine
  (_run_sos_cmd/_read_sosreport/_resolve_node_sosreport_dir) matched
  by bare substring, so node 'hana1' silently read 'sosreport-...-
  hana10-...' data. The single helper now requires the node name as a
  delimited token and deterministically picks the newest capture when
  several exist (iterdir order was filesystem-dependent)
  (review round 2, C7/A3)
- Checks whose node prefers sosreport analysis but has no archive are
  SKIPPED. They used to fall through to the live command, which for
  method 'sosreport' executes LOCALLY on the admin machine (no
  ssh/ansible branch matches) and reported the workstation's data as
  the node's result. A per-node report directory missing from the
  base is a SKIPPED too, like a missing file (review round 2, C26)
- The severity of a FAILED check is the highest severity among the
  failed expectations, not the rule's overall severity as an implicit
  floor: CHK_NODE_STATUS is CRITICAL overall but its standby
  expectation declares WARNING, and a standby-only failure reports
  WARNING - the per-expectation severity config was effectively dead
  (review round 2, C9)
- CHK_MAJORITY_MAKER no longer passes vacuously. match_mode 'any' plus
  package-only expectations passed on any first-accessible node
  without HANA packages while never verifying the parsed constraint
  keys - a Scale-Out cluster with no majority maker protection at all
  still PASSED. The verdict now requires the SAPHana avoidance
  constraints (CRITICAL) and warns when resource-discovery=never is
  missing (WARNING - the ndc reference cluster ships without it). The
  package keys stay parsed for the report but cannot drive a
  cluster-scope verdict (review round 2, C10)
- The interactive menu rerun starts from a clean analysis state: only
  check_results was reset, so standby nodes, majority makers,
  detected topology, HANA resource state and the rules engine's
  accumulated results and data-source provenance from run 1 leaked
  into run 2's report. reset_run_state() on both the check and a
  reused engine clears them, and a reused engine refreshes its
  access-config snapshot (review round 2, C14)
- Cluster-scope checks fail over to the next node when the current
  node's result is SKIPPED or ERROR instead of reporting the first
  node's failure as the cluster verdict (previously only
  cluster_retry_if continued). When every node is degraded, the first
  degraded result reports - never a misleading 'No accessible node'
  skip (review round 2, C8)
- The stopped-cluster seed-host discovery actually extracts HANA
  configuration from the scp'd cib.xml again: the remote path in
  ssh_discovery consumed a flat 'sid'/'attributes' shape (plus a 'vips'
  key) that CIBParser.get_resource_config never produced, so it
  silently extracted nothing while its unit test - whose fake encoded
  the broken shape - kept passing. The consumer mapping now lives once
  in cib_parser (sap_hana_info_from_resource_config) and is shared
  with extract_cluster_config_from_cib so the shapes cannot drift
  again; the un-masked test fake mirrors the real producer form
  (verified against a real TDC cib.xml render). The scp'd cib.xml is
  also removed in a finally block now - it sits in /tmp and carries the
  cluster's fence configuration (review round 2, C15)
- More than one HANA-excluded node no longer falls through: both
  parsers collect plural hana_excluded_nodes / majority_makers fields
  (the old loops stopped at the first match), the report assembly
  consumes the plurals but filters stale avoidance constraints of
  removed nodes by cluster membership - the ndc restructure still
  avoids the removed ndc2hana03, which must not surface as a phantom
  majority maker. Legacy singular fields keep the first entry
  (review round 2, C13)
- Re-rendered reports show the ANALYSIS date: the PDF's date row used
  datetime.now() at render time, so an October analysis re-rendered in
  December looked like it was analyzed in December. The row (renamed
  to 'Analysis Date') renders the timestamp saved with the analysis
  YAML; legacy YAMLs without a timestamp and garbage timestamps fall
  back to the render date instead of crashing. One run also carries
  one timestamp now: the YAML filename, the PDF filename and the data
  timestamp field all come from a single captured datetime and can no
  longer straddle a minute boundary (review round 2, C27, C32)
- The executive summary's Failed counter agrees with the report's own
  Failed Checks section: FAILED results with WARNING or INFO severity
  are warnings - the summary used to count every FAILED status (5
  'Failed' over 2 entries in its own section), and INFO-severity
  findings leaked into the Failed list. One partition definition is
  shared by the engine summary, the terminal summary and the PDF
  sections (review round 2, C28)
- The PDF evaluates installation steps through the same three-state
  evaluation as the terminal (review round 2, M4): the renderer
  inlined a naive truthiness count and treated undetermined steps as
  incomplete while the terminal explained them as 'could not be
  determined' (review round 2, C29). evaluate_install_steps moved to
  lib/install_checks.py (owner of the status-dict schema) as THE one
  implementation, re-exported from lib/steps
- Node headings claim replication roles only when they know them: the
  labels 'Node 1 (Primary Site)' / 'Node 2 (Secondary Site)' were
  derived from discovery ORDER and claimed roles nobody had checked.
  The suffix now comes from the SR topology (hana_db_status.
  sr_topology.sites: per-site role + member hosts); nodes absent from
  the topology (majority makers), 'unknown' roles and missing
  topologies get no suffix - no false role claims, ever
  (review round 2, C32)
- IP validation accepts legal compressed IPv6 addresses: the
  hand-rolled regex rejected every compressed form except ::1/::, so
  real cluster addresses like 2001:db8::1 or fe80::1 were dropped from
  the report as invalid. is_valid_ip delegates to the stdlib
  ipaddress module (which also accepts zone-suffixed knet/corosync
  addresses like fe80::1%eth0) with an all-digits guard because
  ipaddress would otherwise read '10' as 0.0.0.10 (review round 2, C33)
- The rerun 'packages missing' pre-check actually sees the last
  report: it globbed 'health_check_report_*.yaml', a filename the
  writer never wrote ('{YYYYMMDD_HHMMSS}_{cluster}.yaml'), so it could
  never detect package/command issues on reruns. find_analysis_yamls
  is THE shared reader - matching the writer's scheme, excluding
  config snapshots ('..._config.yaml'), state files and unrelated
  YAMLs (review round 2, C34)
- The install-status heuristics stop claiming healthy states from
  false positives: a fence device line must itself carry 'Started'
  (unrelated started resources used to flip a stopped fence to
  'configured'); boot autostart requires corosync AND pacemaker
  enabled (either one used to count); 'Overall Status: Unknown' no
  longer counts as subscription-registered and any stray .repo file
  proves nothing; a /hana/ mount is the shared filesystem, not a
  HANA installation - /usr/sap (with an HDB instance directory for
  collected archives) is the marker, so majority makers and ASCS-only
  app servers are no longer reported as HANA nodes
  (review round 2, C20, C21, C22, C36)
- scan_sosreports_recursive uses the same phantom-hostname resolver as
  discover_sosreports (etc/hostname, filename segment before the case
  ID, crm_report collector) - it still split parts[1] and invented
  nodes like 's4' for hyphenated hostnames, and an unresolvable
  directory now yields no entry at all (review round 2, C24)
- CHK_CLONE_CONFIG fails closed instead of open: missing clone data is
  no longer a PASSED - no SAPHana resources at all means SKIPPED
  (not applicable), SAPHana resources with unreadable clone config
  means FAILED at the rule's CRITICAL severity, and undeterminable
  resource existence fails with the reason named
  (review round 2, C25)
- '--skip access' is no longer reported as 'Access discovery failed'
  in NEXT STEPS - a deliberately skipped step is not a failure
  (review round 2, C35)
- '--ansible-group' works: the inventory parser now records each
  host's group chain (its nested children groups plus implicit 'all')
  in the host info - the group filter compared against a 'groups' key
  the parser never produced and silently dropped every host unless
  the group was literally 'all' (review round 2, C11)
- The SR topology 'role' field uses the same vocabulary in both paths:
  primary/secondary/unknown, with the raw replication mode
  (sync/syncmem/async) in its own replication_mode field. The live
  parser stored the replication mode in role and never labelled a
  real secondary; the PDF's node role suffixes and topology table
  benefit directly (review round 2, C38)
- The HADR missing-provider-file fix recommends the package that
  actually ships the files: resource-agents-sap-hana-scaleout on
  legacy Scale-Out clusters, resource-agents-sap-hana on Scale-Up
  (review round 2, C39)
- The install guide's cluster-setup example matches the -i reference
  and real clusters again: op monitor role=Unpromoted/Promoted (not
  the removed Slave/Master spellings), 'with Promoted', and the
  colocation score 2000 used by every captured cluster
  (review round 2, C40)
- 'Analyze all clusters together' no longer discards the extracted
  cluster configuration: the merge guard required a pre-registered
  cluster entry which the all-clusters and '(unknown)' selections
  never created, so SID/VIP/STONITH data vanished silently. All
  clusters get registered and the merge creates the entry when
  missing; empty extractions create nothing (review round 2, C23)
- Silent exception handling turned visible at the five highest-impact
  sites (review round 2, E1): the dispatch GateRegistry still fails
  open as documented, but an unknown gate name (manifest/registration
  drift) and a crashing gate function now log warnings, and the
  dispatch manifest validates its gate names against the registered
  gates at load time; the final installation-status probe fails CLOSED
  - a crashed probe used to leave 'installation complete' at its
  default True and reported a fully configured cluster, now all seven
  steps become undeterminable and the crash is logged; the update
  check writes a DEBUG diagnostic instead of a bare silent pass; the
  CIB config extraction in the sosreport discovery logs its crash
  instead of vanishing into 'except: pass'; and HANA discovery
  distinguishes SSH transport failures from absent attributes - an
  unreachable node no longer reads as 'nothing configured' (the
  executor returns the transport reason in the output, remote command
  failures have empty stdout, and every transport-level probe failure
  is summarized in a warning)
- Failed ssh/scp/ansible executions carry their stderr reason (E2):
  an SSH key problem surfaced as the generic 'command produced no
  output (service down)'. run_ssh appends stderr only for transport
  failures (exit code 255 - ssh itself failed); remote command
  failures keep pure stdout so 'unreachable' stays distinguishable
  from 'command not installed'. scp, ansible and local shell failures
  carry their stderr unconditionally; success output stays pure
  stdout
- Empty or corrupt YAML files produce clean errors instead of
  tracebacks (E3): --report on an empty analysis YAML renders nothing
  silently no more, --suggest auto no longer crashes with an
  AttributeError on an empty last_run_status.yaml, and a corrupt
  saved access config under SAP_HA_CHECK_REUSE_CONFIG falls back to
  fresh discovery instead of bricking every start
- Temp hosts files no longer leak in /tmp and the -D restart survives
  python -m (E4/E8): the interactive and command-line hosts flows
  register their temp files for cleanup (at exit), both execv restart
  sites go through one restart_process_without_flags helper that
  cleans up explicitly (execv bypasses atexit) and re-enters via
  'python -m sap_cluster_checks' when started that way - exec'ing the
  __main__.py file broke relative imports
- The '-u' delete option asks for confirmation like the post-run
  menu's delete (E6): it used to delete every saved result, config
  and PDF immediately; declining keeps the files and continues with
  the existing configuration
- NEXT STEPS no longer claims 'cluster not running' from a crashed
  probe (E7): the undeterminable state is named as such with manual
  verification commands (E7)
- check_sosreports_on_nodes with an empty node list returns an empty
  dict instead of a ThreadPoolExecutor ValueError (E5)
- CIBParser.get_properties parses the properties (C16): the parser
  expected the colon style ('stonith-enabled: true') that pcs never
  prints - every real 'key=value' line was rejected by a ':'-gate and
  the result was 0 entries from every cluster (reproduced live on a
  TDC cib; 11 properties now parse, stonith-enabled included). The
  two unit tests pinning the broken shape (asserting real 'key=value'
  lines parse to nothing) were replaced with truthfulness pins
- _run_pcs no longer caches FAILED commands (C17): the cache hit
  returned True unconditionally, so a failed pcs call replayed its
  error output as a success on every later call with the same key
- Hostnames are validated at ingestion (S4): node names come from
  remote-controlled output (corosync.conf, crm_node listings, the
  sosreport /etc/hostname content) and flowed unchecked into saved
  configs - the executor's connection-time check was the only gate,
  far too late for config storage, report labels and directory names.
  executor.valid_hostname (alnum/hyphen/dot labels) filters at every
  ingestion site; rejected names are logged, never silently dropped
- Fence-secret ingestion shares the executor's secret vocabulary
  (S5): the discovery-time fence parameter filter only excluded keys
  containing 'pass', while the redaction knows secret, token, api_key,
  access_key and SNMP community strings - a widened probe or an agent
  printing more would have stored the secrets into the saved cluster
  config. executor.is_secret_key is THE one vocabulary for ingestion
  and redaction
- The update check stops fetching the network as root (S6): the git
  fetch on every interactive start ran privileged in the typical
  sudo invocation - a network call root never explicitly asked for.
  Privileged runs skip the whole remote comparison. The interactive
  guide's claims about a '20s auto-declining update prompt' and an
  'auto-restart after update' (neither ever existed in the code) are
  replaced by the real behavior: a passive behind-notice, manual
  'git pull', and the menu auto-timeouts that do exist
- Attribute lines no longer leak across resource blocks in
  CIBParser.get_resource_config (C18): a non-SAPHana definition line
  (alien resource, fence clone, group) never reset the capture
  context, so a foreign clone's clone-max= overwrote the last SAPHana
  resource's value. Definition lines now delimit the blocks; the
  missing-own-clone-max case stays missing instead of inheriting one
- The stonith-type probe understands modern pcs output (C19):
  '(class=stonith type=fence_xvm)' joins the legacy 'stonith:'
  token in the grep - stonith_type silently vanished from discovered
  configs on RHEL 9/10 clusters
- The primary-VIP name pattern matches real resource names (C30):
  rsc_vip_<SID>_<INST>_primary, rsc_ip_<SID>... and the classic
  vip_<SID>_<INST> (whose HDB-segment names the old pure-digits-tail
  regex never matched either). Non-primary markers (readonly, slave,
  secondary, ASCS/ERS) never become the primary; first-wins so a
  suffixed VIP cannot overwrite the primary (TDC primary 124 vs
  readonly 126)
- CIBParser.get_nodes is section-aware and junk-free (C31): tokens
  after ANY ':' became node names - bulleted ' * Node x (1): online,
  feature set 3.20.1' lines contributed 'online'/'feature'/'3.20.1'
  (all valid-looking hostnames) and bracketed lists contributed
  '[' and ']'. The flat, bulleted and bracketed renderings parse by
  their shapes; only plausible hostnames enter the list
- The HADR global.ini collection is case-insensitive as designed
  (C5): the section-prefix filter lowercased nothing, so admin-
  written [HA_DR_PROVIDER_HANASR] sections were discarded before the
  validator's case-insensitive lookup could ever see them; keys are
  stored lowercased so PROVIDER=-style keys validate too
- Cluster resource configuration parses once per run (P3):
  get_cluster_resources_config re-ran 6-7 'pcs -f cib' subprocesses on
  every caller - including per-rule paths - for the SAME cib (~25
  subprocesses per run). The summary is cached on the engine (failures
  uncached), invalidated by reruns (C14) and access-config changes
- Preflight availability probes cache per (node, method, user,
  command) for the run (P1): every rule used to re-open an SSH
  session for the same 'command -v' probe, roughly doubling live
  walltime. MISS results cache too - a remote command's availability
  does not change mid-run, and the misses were the repeated cost
- The installation-status probe chain (~15 commands) runs once per
  (node, method, user) per run (P2) instead of once per call site
  (final status, report data, next-steps, install-guide lookups);
  callers receive deep copies they cannot corrupt. discover_hana_info's
  15 serial discovery calls remain (one-shot, discovery-time only) -
  parallelizing them is a separate change
- The '-u' resource scan walks once instead of twelve times (P4):
  ~12 separate '**' globs each descended INTO extracted sosreport
  trees - hundreds of files per report, classified as nothing, again
  and again. A single os.walk classifies everything and prunes
  sosreport subtrees plus venv/.git/__pycache__/node_modules/.cache.
  An archive nested inside an extracted sosreport is that report's
  own packaging, not a user resource - no longer listed. former_results
  also recognize the writer's '{YYYYMMDD_HHMMSS}_{cluster}.yaml'
  analysis naming (C34 alignment) alongside the legacy name
- The 'Health Check Results' line comes from the same summary
  definition as everything else (M7): one run printed three
  independently computed summaries, and the second one re-counted
  with its own filter (every FAILED status), disagreeing with the
  summary printed right before it. results_count_line shares
  summarize_check_results and gives WARNING-severity findings their
  own slot; the maintenance-mode branch derives its list from the
  same counts
- Dead code removed (M2): the RuleDefinition 'requires' field (no
  schema key, no YAML rule used it, no consumer enforced it), the
  unreachable TimeoutExpired handler in _run_sos_cmd (the executor
  turns timeouts into (False, reason) itself), the month-stale
  'TODO: Add CHK_*.yaml rules' comment over a 22-rule directory, and
  the never-filled 'operations' list in resource dicts (the
  Operations: section steering stays - it stops operation lines
  polluting the instance attributes)
- The sos-extensions probe key 'sos_extras_installed' is renamed
  sos_installed (M8): it checks the BASE sos package with
  'rpm -q sos' - 'sos-extras' is not a package, extras.d is a
  deployed config directory. Note: the whole sos-extensions trio
  (check/configure/remove) has no callers in the live flow and
  awaits an explicit keep-or-remove decision
- The README's PDF color recipe describes the real mechanism (M5):
  the documented 'PdfColors = RedHatColors / NeutralColors' aliases
  never existed - the colors live in the PdfColors class in
  report/theme.py and editing a value takes effect everywhere
- The 'parallel or sequential' comment over the thread-pool
  executor claimed a sequential mode that never existed (M6)
- The plain CI test job runs the renderer tests too (T4): fpdf2 +
  poppler-utils are now installed in the pytest matrix job (the PDF
  path only ran once per push in the coverage job) and fpdf2 joined
  the [test] extra
- The report data model and exit codes are pinned by tests (T1-Rest/
  T3-Rest): the ClusterReportData to/from-dict and YAML roundtrips
  (the --report offline-transfer contract), unknown-key tolerance for
  newer-tool YAMLs on older tools, show-config smoke and - caught by
  the empty-file negative - show_config crashed on an empty config
  file (E3 family) and now renders an honest regenerate hint; the
  exit code contract (FAILED=1, install incomplete=2, all passed=0)
  and the last_run_status.yaml write are pinned for cron/CI use
- The hana2 replay corpus is current and the replay asserts success
  (T6/T7): the scale-out replay test globbed '2026*.yaml' - empty
  from 2027 on - and now uses the shared analysis-YAML reader; the
  hana2 replay only asserted 'the flow exited' while the corpus was
  long drifted (rule live_cmds evolved since recording), which the
  entry-failover (C8) surfaced as missing-pair errors. The corpus was
  re-recorded live against the healthy hana2 cluster (40 passed /
  0 failed) and the replay now asserts exit 0 AND that the analysis
  YAML parses back into the data model with the cluster nodes
  (the --report contract, end to end)
- No silent exception swallows remain in the package (E1-Rest): all 47
  'except Exception: pass' sites - data-optional parse guards in the
  sosreport discovery, install status, interactive flows, engine
  HADR reconstruction and CLI - now log their swallow at DEBUG with a
  per-site context message. The operational behavior stays (swallow
  and continue); only the silence is gone. A meta-test pins the
  invariant so a new silent swallow cannot be introduced
- SSH probe exceptions are WARNING-visible (E1-Rest/T7): the executor
  turns ordinary connection failures into (False, reason) tuples, so
  an EXCEPTION in a probe is never an ordinary 'host down' - it was
  debug-invisible, which let corpus drift (and in the field, tool
  bugs) masquerade as 'node unreachable'. check_ssh_access and the
  machine-id probe log warnings now
- SAP workload classification - the ASCS/ERS extension seam: a cluster
  carries a SET of SAP workloads (sap_hana and/or sap_app - the
  cost-optimized S/4HANA architecture manages HANA system replication
  AND ASCS/ERS instances in one pacemaker cluster). New
  lib/sap_workloads.py detects the workloads from the resource
  configuration (SAPHana* vs SAPInstance/SAPStartSrv agent types,
  RHEL 8-10 stable); rules can declare workload_filter beside
  topology_filter (schema updated in the same change; unset = all
  workloads, so every existing HANA rule keeps running unchanged);
  the check object carries the detection, gate registry gains
  sap_hana_workload/sap_app_workload gates, and post_config_phase1
  derives the set from the (P3-cached) resource configuration - no
  new subprocesses, works live and offline. Full ASCS/ERS check suite
  is follow-up work; the extension map (comparison table, rule set
  proposal, RHEL-doc references) is docs/sap-app-cluster-architecture.md
- Tautological tests pin real behavior (T5): the resource-state
  display assertions re-implemented the production replace() on
  literals - they now call the extracted format_resource_state
  formatter (with None->unknown and unknown-enum robustness negatives);
  the clone_max partial-config and empty-string tests asserted
  'status in (PASSED, FAILED)', which matched whatever happened to
  come out - they now pin PASSED exactly and the FAILED-undeterminable
  outcome (the honest C25 result the membership assertion masked)
- tests/unit/conftest.py ends the mini-harness duplication (T8/T10):
  shared ssh_mock_host / sos_mock_host factories replace the
  hand-rolled _Host classes in three test modules, and the last
  sys.path hack (a sibling-constant import that pyproject's pythonpath
  already covers) is gone - no test manipulates sys.path anymore
- Synthetic test fixtures verified to RFC1918-only addresses (T9):
  real hostnames and IPs appear solely in the intentionally-captured
  replay corpora (their whole value); no synthetic test leaks lab
  addresses

## v3.0.0 (2026-12-10)

Breaking: the import path matches the distribution name, and sosreport
archive extraction is uniformly hardened.

### Breaking

- The Python import path drops the generic `tool` wrapper namespace:
  `tool.sap_cluster_checks.*` becomes `sap_cluster_checks.*`, so
  `pip install sap-cluster-checks` finally maps to the expected import.
  A top-level package named `tool` was a collision-prone squat on a
  generic word and permanently out of sync with the wheel name. The
  `sap-hc` command, the `sap-cluster-checks` distribution name, and the
  repository URL are unchanged - only direct importers are affected.
  The rename ships now, before first real adoption, deliberately and
  cleanly WITHOUT a compatibility shim.

### Fixed

- Archives discovered by the interactive usage scan (`-u`) are now
  validated with the same sosreport archive safety checks as `-s`
  before extraction. Previously `extract_sosreports_parallel` ran tar
  on unvalidated archives, leaving a second extraction path outside
  the v2.2.1 trust boundary (path traversal members are written
  outside the target directory by GNU tar)
- Sosreport archive extraction now goes through a single hardened
  entry, `archive_safety.run_sosreport_extraction`, used by both the
  `-s` analysis path and the `-u` usage scan: validate first, then tar
  with `--no-same-owner --no-same-permissions` on every format
  variant. Previously only the `-s` path carried the
  privilege-stripping flags; running as root, the `-u` path restored
  archived uid/gid and permission bits (setuid included) from
  untrusted diagnostic data. The `--no-same-permissions` flag also
  makes a separate setuid-member check in the validator redundant for
  these paths. The unified entry prevents validation and tar hardening
  from drifting apart between branches again
- The Spinner Unicode probe no longer writes control characters to
  redirected (non-tty) stdout; the animation it prepares only runs on
  a terminal anyway

## v2.3.0 (2026-12-10)

Security-relevant cluster checks (P3): two new rules, two tightened.

### Added

- CHK_COROSYNC_CRYPTO: totem crypto_cipher/crypto_hash configured and
  /etc/corosync/authkey present with restrictive permissions - corosync
  inter-node traffic (including CIB replication) should be encrypted and
  node membership authenticated. Live via corosync-cmapctl with a
  corosync.conf fallback; offline from the sosreport corosync.conf
- CHK_TIME_SYNC: chronyd active and synchronized (leap status Normal) -
  clock skew degrades CIB ordering, monitor timing, and log correlation;
  CHK_CIB_TIME_SYNC measures CIB update flow, not the clock

### Changed

- CHK_SETUP_VALIDATION now enforces the stonith-action VALUE ('reboot');
  'off'/'poweroff' can fence without a reboot and leave the peer
  believing the node died while it still runs
- CHK_STONITH_CONFIG warns about literal passwd=/password= fence
  parameters (CIB credentials are readable on every node and end up in
  sosreports); live_cmd gains the attribute-level 'pcs stonith config'

31 checks dispatched; ndc replay corpus covers all new commands
(zero missing pairs in the replayed full run).

## v2.2.1 (2026-12-10)

Security patch: untrusted sosreport archives are validated before
extraction (external security review).

### Security

- access/archive_safety.py: every archive is listed (never extracted
  during the check) and rejected when members escape the extraction
  directory (absolute paths, '..' components, symlink escapes),
  contain character/block device nodes, or when the archive does not
  look like a sosreport at all (no sosreport-* top-level directory
  and none of the sos markers). A rejected archive is refused with
  the reason instead of extracted. FIFO members are allowed - real
  sosreports carry them (systemd plugin, run/systemd/sessions/*.ref)
  and extracting one is harmless; verified against real lab archives
- SECURITY.md: Trust boundaries section - the sosreport validation,
  ansible control nodes documented as part of the trusted
  administration plane (standard Ansible model), strict host keys,
  argv-list execution

## v2.2.0 (2026-12-09)

The findings release: every open item from the external findings list
resolved, plus scale-out detection fixes found and verified live on
restructured clusters and recorded into the SSH replay corpus.

### Fixed (cluster detection, live-verified on ndc)

- Majority-maker parsing: find_all joined the marker value with every
  'avoids node' line into a malformed comma string; now a single-match
  marker plus a SAPHana-filtered constraint fallback
- Topology detection on pcs 0.11+: 'pcs resource show' is replaced and
  'crm_mon -1' without -r omits stopped clones; fallback chain is now
  pcs resource status -> show -> crm_mon -1 -A -n -r -> cib.xml
- HANA landscape from the hana_<sid>_glob_topology CIB attribute when
  hdbnsutil under-reports (standby secondaries)
- latent NameError on the HANA-offline path (structurally detached
  methods in hana_status.py), menu spin on closed/pseudo stdin,
  empty 'Failed to get data' error messages

### Added

- Post-run menu: [p] saves the PDF and quits, [q] plain quit; Enter
  and EOF default to quit, consistent with the 20s auto-quit
- SOSreport collection: standby nodes are included (crm_node -l) and
  interactive runs offer a numbered node-exclusion list
- CHK_MAINTENANCE_MODE is dispatched (28th check) with a dedicated
  CLUSTER IN MAINTENANCE MODE result box
- sos 4.x label-named sosreport discovery via the crm_report collector

### Fixed (from the external findings list)

- Installation summary no longer reports unknown steps as missing
- Standby nodes make 'All nodes online' false and fail node status
- Quorum check runs on Scale-Out; verbose PDF lists skipped checks;
  separator widths unified (63); standby-list rendering; PDF sites,
  clickable links, recommendations wording; [LOAD] truncation;
  em-dash-free rule files; report step summary semantics

### Testing

- 571 tests; ndc Scale-Out SSH replay corpus (5 nodes, restructured
  cluster, HANA-offline paths); phantom-stopped detection pinned;
  majority-maker/cluster-type parsers pinned against real outputs

## v2.1.0 (2026-12-08)

The consolidation: sap_hana_healthcheck's refactored base merged into
this repository. The external CLI surface is unchanged (flat flags,
bare hosts, no-args interactive flow); internally the pipeline is
dispatch-manifest-driven and split into focused modules.

### Security

- One argv-list executor for every remote call (no shell=True, no
  StrictHostKeyChecking=no); strict host keys by default with
  --trust-new-hosts opt-in; pcs against extracted cib.xml as argv;
  {file} substitution shell-quoted
- Per-check live-to-archive fallback with honest provenance

### Structure

- Unified executor (argv-list SSH/SCP, recording mode with redaction)
- Engine execution improvements: _collect_from_sosreport factoring,
  per-check fallback, deterministic data-source summary
- cli.py split (3,229 -> 1,292): dispatch-driven steps, phase hooks,
  standby machinery in lib/steps.py; menu behind MenuContext in
  lib/menu.py; config extraction, next-steps advice, node hardware
  in focused lib/ modules
- Report-from-YAML as the single render path
- SSH replay corpus: discovery and the full check flow testable
  offline
- Rules split into focused modules: rules/operators.py (expectation
  operators), rules/dispatch.py (manifest model and loader); PDF
  generation split into report/theme.py and report/sections.py behind
  the report_generator facade
- Logging for diagnostics: rule loading and debug output go to stderr
  (WARNING by default, -v INFO, -vv/--debug DEBUG); the pretty
  terminal output stays on stdout
- Community scaffolding: CONTRIBUTING.md and SECURITY.md aligned with
  the SAP LinuxLab guidelines, issue templates, pre-commit config

### Quality and CI

- ruff as the single linter/formatter (line length 100)
- CI runs on pushes and PRs to main and dev: lint gate, test matrix
  Python 3.9-3.14, coverage job, Dependabot for Actions pins
- Docs-consistency tests: README check count pinned to the dispatch
  manifest; rule operators validated against the engine
- CLI smoke tests (python -m and the flat wrapper)
- Test suite grown from 491 to 536 tests, including pure-logic
  extractions of the menu, interactive startup grouping, SR topology
  parsing, and the Red Hat doc URL table

### Fixed

- RHEL 10 pattern-based location constraints and truncated ANGI
  resource names in majority-maker detection
- find_all duplicates no longer joined into malformed values
- Site names read from the SAPHanSR Global line (the Host-table
  score column broke the old parse)
- Phantom node from sosreport filename splitting (etc/hostname is
  authoritative)
- pcmk_host_map quotes and space-separated pairs in the PDF
- Node IPs and CPU/RAM collected per node (live, with the primary IP;
  archive fills unreachable nodes)
- NameError in the verbose-PDF path and the interactive 'd' option
  (show_config/delete_config were called without import); ImportError
  on the menu 'show configuration' option (wrong relative import)
- '(unknown)' cluster placeholder no longer mangled into a malformed
  PDF filename (__unknown__)
- 17 deprecated fpdf2 ln=True calls migrated to new_x/new_y

## v2.0.0 (2026-12-02)

Breaking: the flat ~30-flag CLI became subcommands. Retired action flags
(`--access-only`, `--show-config`, `--list-rules`, `-F`, `-R`, `--suggest`, ...)
exit with a migration hint naming the new form. Everyday invocations are
unchanged (implicit `check`).

### Data access

- Live SSH is the preferred data source even when analysis starts from
  SOSreports; the archive fills the gaps per check (fallback annotated in
  each result). `--offline` forces archive-only analysis for historical
  SOSreports
- Deterministic data-source summary that discloses mixed live+archive runs

### Structure

- `cli.py` split (3,289 -> 905 lines): `ClusterHealthCheck` lives in
  `orchestrator.py` as a thin delegation facade (public surface unchanged),
  implementation in focused subcomponents (`steps`, `cluster_config`,
  `install_status`, `menu`, `next_steps`)
- SOSreport-mode discovery prefers reachable SSH nodes for live data

### Honest reporting

- A rule that raises during execution surfaces as an ERROR result instead
  of silently vanishing from the run
- End-to-end coverage of the unhealthy-run path (interactive menu, advice
  text, report with failures) over the offline replay corpus

### Security

- One argv-list executor for every remote call - no `shell=True`, no quote
  escaping anywhere in the ssh path; ssh host/user values validated
- SSH host keys verified strictly by default (`StrictHostKeyChecking=yes`);
  opt-in first-contact trust via `--trust-new-hosts`
- The last `shell=True` sites removed (pcs against sosreport-extracted
  cib.xml); sosreport paths quoted before entering local shell commands
- SSH recording mode redacts secret-shaped values (fence-agent credentials)
  before anything is written, with restrictive file creation

### Packaging

- Installable package `sap-cluster-checks` (src/ layout, pyproject.toml)
  with the `sap-hc` console script and `python -m sap_cluster_checks`
- Health-check rules ship as package data; `cluster_health_check.py`
  remains as a self-bootstrapping wrapper for checkout usage
- `deploy.sh` ships the package directory as a pip-less standalone layout

### Restructure

- The 3,892-line `discover_access.py` monolith split into focused modules
  (models / config / discovery / sosreports)
- Install-guide texts as a data structure; host-hardware overview per node;
  PDF resource agents show bare names

### Testing and CI

- 142 unit tests (from zero) plus 21 pinned YAML rule cases
- Offline SSH replay: discovery runs in tests without a cluster
  (recorded corpus, `SAP_HC_RECORD` to re-record)
- GitHub Actions CI runs the release offline regression on Python 3.9 + 3.13

### Fixed

- Custom (truncated) ANGI resource names parsed correctly
- Multiple offline-mode false failures (phantom node, unverifiable age
  checks, role parsers, missing sosreport files now SKIPPED with paths)
- `pcmk_host_map` quotes no longer leak into the PDF host-mapping table

## v1.0.0 (2026-11-26)

Initial stable release - the pre-refactor baseline. Repository hygiene
pass: vendored Red Hat PDFs and `dist/` artifacts removed (linked by URL),
`deploy.sh` source path fixed with existence guards.
