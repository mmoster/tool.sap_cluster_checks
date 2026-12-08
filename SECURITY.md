# Security Policy

## Supported versions

| Version | Supported |
| ------- | --------- |
| 2.1.x (`main`) | Yes - active development and fixes |
| 1.x | No - end of life; superseded by the consolidated 2.x tool |

## Scope

sap-cluster-checks is a **read-only** health check tool for SAP Pacemaker
clusters. It executes diagnostic commands over SSH or Ansible, or analyzes
SOSreport archives offline, and never modifies cluster state. Security
reports are still welcome for anything that could expose credentials,
execute unintended commands, or process untrusted input unsafely
(for example, malicious content in a SOSreport archive).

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
