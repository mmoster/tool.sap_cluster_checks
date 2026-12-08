---
name: Feature request
about: Suggest a new health check or a tool improvement
title: "[FEAT] "
labels: enhancement
assignees: ""
---

**What should the tool detect or do?**
Describe the cluster condition you want validated (for a new check) or the
workflow you want improved.

**Why is it useful?**
Which misconfiguration or incident would this have caught? If you have a
SAP Note, Red Hat KCS, or documentation reference for the correct target
state, link it - rule YAMLs encode documented expectations.

**Example data (for new checks)**
Paste (redacted) command output from a healthy and, if possible, an unhealthy
cluster. Checks need both a live command source and, if the data exists in
SOSreports, an offline source path.

**Scope check**
New checks are declarative rule files - see
[docs/EXTENDING_HEALTH_CHECKS.md](../blob/main/docs/EXTENDING_HEALTH_CHECKS.md)
for the three-layer schema (source, parser, validation) and how to wire a
check into `rules/check_dispatch.yaml`.
