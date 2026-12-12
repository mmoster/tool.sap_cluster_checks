# Security Policy

## Supported versions

<!-- Keep this table in sync with version.py: tests/unit/test_docs_consistency.py
     pins both the supported line and the README release link against the
     package version, so a stale table fails CI instead of shipping. -->

| Version | Supported |
| ------- | --------- |
| 3.x (`main`) | Yes - active development and all security fixes |
| 2.x | Security fixes only - upgrade to 3.x for the hardened extraction
  paths, ingestion validation and the full Review Round 2 security
  series (S1-S6) |
| 1.x | No - end of life; superseded by the consolidated tool |

## Scope

sap-cluster-checks is a **read-only** health check tool for SAP Pacemaker
clusters. It executes diagnostic commands over SSH or Ansible, or analyzes
SOSreport archives offline, and never modifies cluster state. Security
reports are still welcome for anything that could expose credentials,
execute unintended commands, or process untrusted input unsafely
(for example, malicious content in a SOSreport archive).

## Trust boundaries

**SOSreport archives are untrusted input and are validated before
extraction.** Archives come from third-party systems; before anything is
written to disk, every archive passes `archive_safety.validate_sosreport_archive`:

- member paths must stay inside the extraction directory (no absolute
  paths, no `..` components - the classic tar-slip path traversal)
- symlink and hardlink targets must not escape the extraction directory
- character and block device nodes are rejected (sosreports never
  contain them; FIFO members are allowed - real sosreports carry them
  and extracting one is harmless)
- the archive must look like a sosreport (a `sosreport-*` top-level
  directory or the known sos markers); anything else is refused with the
  reason instead of extracted

A rejected archive is skipped with an error message; it is never
extracted. Even validated archives should still be analyzed on an
isolated system when they originate outside your organization.

**Ansible control nodes are part of the trusted administration plane.**
When the tool reads cluster access from an Ansible inventory (or uses
Ansible-managed SSH access), the control node - and whoever operates it -
is assumed to be authorized. This is the standard Ansible trust model:
the inventory already holds the credentials and host lists of every
managed system. Compromise of the control node compromises the
infrastructure regardless of this tool; hardening the control node is
outside the tool's scope.

SSH-based access uses strict host key checking by default
(`--trust-new-hosts` opts into first-contact acceptance), and every
remote command runs as an explicit argv list (never `shell=True`).

## Reporting a vulnerability

**Do not open a public GitHub issue for security problems.**

Instead, use [GitHub private vulnerability reporting]:
"Security" tab -> "Report a vulnerability" on the repository page.
If private reporting is unavailable, contact the maintainers listed in the
repository owner profile.

Please include:

- The tool version (`sap-hc --version`) and Python version
- The access method used (local, SSH, Ansible inventory, SOSreport)
- A minimal reproduction or the offending input (redact hostnames, IPs,
  and credentials)
- The potential impact

You should receive a response within a few days. Please do not publicly
disclose the issue until a fix is available.

## Safe usage notes

- The tool only requires read access to the cluster nodes it inspects.
- Prefer a dedicated, low-privileged technical user for SSH-based runs.
- SOSreport archives from third parties are untrusted input: analyze them
  on an isolated system.

[GitHub private vulnerability reporting]: https://docs.github.com/en/code-security/security-advisories/guidance-on-reporting-and-writing-information-about-vulnerabilities/privately-reporting-a-security-vulnerability
