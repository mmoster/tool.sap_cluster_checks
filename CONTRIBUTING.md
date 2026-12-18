# Contributing to sap-cluster-checks

Thanks for your interest in improving **sap-cluster-checks**, the read-only
health check tool for SAP Pacemaker clusters (live and offline SOSreport
analysis). Contributions of all kinds are welcome: code, tests,
documentation, bug reports, and feature requests.

This project follows the [SAP LinuxLab developer guidelines].
In short:

- **Do** keep it simple, follow the existing coding style, write tests for
  new functionality, and squash your commits.
- **Don't** commit directly to `main`, merge your own pull requests, or
  submit code that has not been reviewed and understood by a human.

## Reporting issues

- **Bugs and feature requests:** open a [GitHub issue]. Include the tool
  version (`sap-hc --version`), the operating system and cluster topology,
  and the YAML report (redact hostnames/IPs if required).
- **Questions and discussion:** use [GitHub Discussions].

## Development setup

```bash
git clone https://github.com/mmoster/tool.sap_cluster_checks.git
cd sap_cluster_checks
python3 -m venv .venv && source .venv/bin/activate
pip install -e .[test]
```

Requirements: Python >= 3.9. The only runtime dependency is PyYAML;
`fpdf2` is optional (PDF reports) via `pip install -e .[pdf]`.

## Project philosophy

Four rules shape most code decisions here:

- **Read-only operation, always.** The tool never modifies Pacemaker,
  Corosync, or SAP HANA configuration, and never writes to analyzed
  SOSreport archives. Suggestions are advisory text; remediation is
  done by the administrator, never automated.
- **Declarative rules over hardcoded checks.** Health checks are YAML
  (`rules/health_checks/CHK_*.yaml`); Python is the engine. Every rule
  separates data collection, parsing, and validation - the identical
  validation runs against live systems and offline SOSreports.
- **Fail safe and degrade gracefully.** Missing data is SKIPPED with a
  reason, never a crash or a false FAILED; broad exception catching is
  acceptable at error boundaries so one broken check cannot take down
  a run.
- **Honest status reporting.** A check never reports PASSED when it
  could not validate anything; edge states (partially running,
  standby, offline) are modeled explicitly, never collapsed into a
  binary good/bad.

## Running the tests

The test suite must pass before a pull request can be merged:

```bash
pytest              # full suite
pytest tests/unit   # unit tests only
ruff check .        # lint
```

New health checks and bug fixes require test coverage. Unit tests replay
captured cluster outputs (SSH fixtures / SOSreport corpora), so no live
cluster is needed to run the suite.

Known flake guards (do not "fix" these in tests): the PDF header
clock is frozen in the rerender-identity test; analysis YAML filenames
carry second granularity, so two-run tests sleep 1.1 s; `monkeypatch`
must own environment variables that `main()` writes.

## Adding tests

Which kind of test you write depends on what you changed:

| You changed... | You write... |
|---|---|
| A health check rule (`CHK_*.yaml`) | Acceptance cases in the rule YAML - no test file at all |
| Engine or Python behavior around checks | A unit test replaying captured output (corpus) |
| Report/PDF rendering | A unit test rendering from a saved analysis YAML |

### Acceptance cases (rule YAML only)

Specification and evidence travel in the rule file: every enabled rule
carries its cases under `acceptance:`, and CI executes them through the
real loader, parser, and validation logic
(`tests/rules/test_acceptance.py` - the gate fails a rule without at
least one case). `sap-hc --try-rule CHK_X.yaml` runs the same
comparison offline while you write the rule. Large outputs go into
`tests/rules/fixtures/<CHECK_ID>/` and are referenced via `input_file:`.
Full reference: [docs/EXTENDING_HEALTH_CHECKS.md](docs/EXTENDING_HEALTH_CHECKS.md).

### Capturing real output as a test corpus

Unit tests replay captured cluster outputs, so no live cluster is
needed to run the suite. To capture one:

```bash
SAP_HC_RECORD=my_corpus.jsonl sap-hc hana-03 hana-04    # live run, recorded
```

Every executor call (SSH, local, Ansible, and the sosreport tar
extraction path) appends one JSON line with host, command, and output
- recording never changes behavior. Redact secrets and hostnames as
your data handling requires, then commit the corpus under
`tests/fixtures/ssh_replay/`.

Tests replay it with the helpers in `tests/unit/ssh_replay.py`:

```python
from ssh_replay import load_corpus, make_replayer

corpus = load_corpus(REPO_ROOT / "tests/fixtures/ssh_replay/my_corpus.jsonl")
monkeypatch.setattr(executor_mod, "run_ssh", make_replayer(corpus))
```

Replays **fail loudly** on a `(host, cmd)` pair the corpus does not
contain - if the engine starts asking a new command, re-record the
corpus instead of widening the matcher. `any_host_fallback=True` is
only for cluster-wide commands whose executing node is
scheduling-order dependent (see `make_replayer`).
Working examples: `tests/unit/test_offline_replay.py` (discovery +
full check flow), `tests/unit/test_offline_replay_scaleout.py`.

### Unit test conventions

- **Rules-engine modules**: name the file
  `tests/unit/test_rules_<module>.py` and declare
  `MODULE_UNDER_TEST = "sap_cluster_checks.rules.<module>"` at the top
  - the module map test (`tests/unit/test_rules_module_map.py`)
  enforces the pairing and fails on a new module without tests.
- **Report/PDF code**: render from a saved analysis YAML and assert on
  the `pdftotext` output (pattern:
  `tests/unit/test_report_from_yaml.py`,
  `tests/unit/test_report_generic_results.py`).
- Prefer behavior over source text: assert outcomes (status, message,
  rendered text), not implementation strings. Source pins are the
  documented exception, not the rule.
- Follow the flake guards listed above, and let `monkeypatch` own any
  environment variable or clock the code under test reads.

## Adding or changing health checks

Health checks are declarative rule files under
`sap_cluster_checks/rules/health_checks/` with a three-layer schema
(source → parser → validation). See
[docs/EXTENDING_HEALTH_CHECKS.md](docs/EXTENDING_HEALTH_CHECKS.md) for the
full guide, including how to register a new check in
`rules/check_dispatch.yaml`.

Rule YAML files are validated against
[schema/rule.schema.json](schema/rule.schema.json) - in CI via
`tests/unit/test_rule_schema.py`, and in your editor via the YAML language
server. To get live validation in VS Code:

```json
// .vscode/settings.json
{
  "yaml.schemas": {
    "schema/rule.schema.json": "sap_cluster_checks/rules/health_checks/*.yaml"
  }
}
```

Other editors: point any JSON-Schema-capable YAML plugin at the same file.
When you add a new engine feature (operator, parser type, custom check),
extend the schema in the same change - the CI test fails otherwise.

## Pull request workflow

1. Fork or branch from the **`dev`** branch.
2. Make your changes, keeping commits squashed and messages meaningful.
3. Ensure `pytest` and `ruff check .` pass locally (CI runs Python 3.9-3.14).
4. Open a pull request **against `dev`**, not `main`.
5. Wait for a code review from another maintainer - do not merge your own
   pull request. Maintainers merge `dev` into `main` for releases.

## Code style and pre-commit

The project uses `ruff` for linting (configuration in `pyproject.toml`).
Using [pre-commit] is recommended to avoid linting and codespell errors
before pushing:

```bash
pip install pre-commit
pre-commit install
```

## Output files

Default output directory is `./results/` (gitignored). The naming has
one hard rule: **state files need stable names because the tool reads
them back on later runs** - `cluster_access_config.yaml` and
`last_run_status.yaml` are never timestamped. Everything else carries
timestamps: report YAMLs and PDFs
(`{YYYYMMDD_HHMMSS}_{cluster}_hc_{hash8}.yaml`,
`{YYYYMMDD}_health_check_report_{cluster}_{HHMM}_hc_{hash8}.pdf`) and
the write-only config reference snapshots (`{ts}_{cluster}_config.yaml`).

## Output streams and logging

The tool writes to three streams with distinct jobs; pick the right one
for every message you add:

- **stdout (`print`)**: the report flow - banners, step progress, check
  results, guides, menus. This is user interface output, formatted for
  a terminal, and it must stay free of diagnostics.
- **stderr (`logging`)**: diagnostics and operational messages. Use the
  module logger (`logger = logging.getLogger(__name__)`) with lazy
  %-formatting. Levels: `debug` for internal detail (shown with `-vv`
  or `--debug`), `warning` for degraded-but-continuing operation,
  `error` for operational failures. The default level is WARNING, `-v`
  shows INFO, `-vv`/`--debug` shows DEBUG - one knob, no separate
  debug-print gates.
- **stderr (plain `print`)**: command-line validation errors that tell
  the user what to fix ("error: last run status file ... is corrupt -
  rerun a health check first"). These are CLI UX, not diagnostics, so
  they stay timestamp-free.

Never gate diagnostic output on an `if self.debug:` print - send it to
`logger.debug` and let the log level decide. Internal failures that
are swallowed must still be visible as `logger.debug` or better (the
E1 error-visibility contract; see `tests/unit/test_e1_error_visibility.py`).

## Human review policy

AI-assisted development is welcome, but every contribution must be
reviewed, understood, and owned by a human maintainer before it is merged
(see the [SAP LinuxLab submission criteria]). Unreviewed generated code
will not be accepted.

## AI attribution

Why no `Co-Authored-By`: that trailer asserts authorship, and authorship
is what the sign-off certifies. Every commit is signed by a human who
reviewed, understood, and owns the change (see the human review policy
above). An AI can neither hold copyright nor certify the origin of the
work, so crediting it as a co-author would blur exactly the provenance
the sign-off establishes.

When AI tools produced part or all of a change, make that visible with
an informational trailer instead:

```
Assisted-by: <tool or model>
```

The trailer documents tool involvement without asserting authorship:
the human committer remains the sole author, and the trailer is
provenance, not credit. This is the Red Hat convention for AI-assisted
contributions.

## Supported platforms

This tool targets **Red Hat Enterprise Linux for SAP Solutions 8.x, 9.x,
and 10.x** (see the [README supported platforms and testing section](README.md#supported-platforms-and-testing)).
SLES for SAP Applications is currently not supported; contributions toward
additional platforms are welcome, but discuss them in an issue first.

[SAP LinuxLab developer guidelines]: https://sap-linuxlab.github.io/contribute/developer_guidelines/
[SAP LinuxLab submission criteria]: https://sap-linuxlab.github.io/contribute/submit_new_repository/
[GitHub issue]: https://github.com/mmoster/tool.sap_cluster_checks/issues
[GitHub Discussions]: https://github.com/mmoster/tool.sap_cluster_checks/discussions
[pre-commit]: https://pre-commit.com/
