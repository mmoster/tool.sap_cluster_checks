---
name: Bug report
about: A health check reported something wrong (or wrong itself)
title: "[BUG] "
labels: bug
assignees: ""
---

**What happened?**
A clear description of what the tool did or reported, and what you expected instead.

**Environment**
- RHEL version: [e.g. RHEL 9.4 for SAP Solutions, RHEL 10.0]
- Cluster topology: [Scale-Up (2+ nodes) / Scale-Out (4+ nodes + majority maker)]
- Resource agent package: [sap-hana-ha (ANGI, RHEL 9+) / resource-agents-sap-hana (classic) / resource-agents-sap-hana-scaleout (classic)]
- Tool version: [output of `sap-hc --version`]
- Python version: [e.g. 3.12; on RHEL 8 note whether python39 from AppStream]

**How did you run it?**
- Access method: [local / SSH / Ansible inventory / SOSreport analysis]
- Command line: [e.g. `./sap_cluster_checks.py hana01 --no-pdf`]

**Report YAML**
Attach or paste the result YAML (timestamped file in the output directory, e.g.
`20261208_..._<cluster>.yaml`). **Redact hostnames, IPs, and credentials before
posting.** The check IDs and statuses in it are usually enough to reproduce the
finding.

```
(paste relevant excerpt here)
```

**Check output (if a specific check is wrong)**
Which CHK_* check misbehaved, and what did the cluster actually look like
(`crm_mon -1`, `SAPHanaSR-showAttr`, ... - redacted as needed)?
