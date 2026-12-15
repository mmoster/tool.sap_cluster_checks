# Supporting SAP Application Server clusters (ASCS/ERS) - architecture notes

Status: extension seam in place (2026-12-11); first rule set PREPARED as
YAML drafts with Red Hat documentation-derived acceptance cases
(2026-12-15, docs/superpowers/specs/2026-12-15-ascs-ers-rules-design.md -
not enabled, waiting for an ASCS/ERS test system and four decisions).
This document is the map for that work. Ground truth for the
SAP application cluster side is the Red Hat documentation set:

- RHEL for SAP Solutions 8/9: "Configuring HA clusters to manage SAP
  NetWeaver or S/4HANA Application server instances using the RHEL HA
  Add-On"
- RHEL for SAP Solutions 9: "Deploying SAP NetWeaver or S/4HANA
  Application Server High Availability with simple mount"
- RHEL for SAP Solutions 8/9: "Configuring a Cost-Optimized SAP S/4HANA
  HA cluster (HANA System Replication + ENSA2) using the RHEL HA Add-On"

## What an SAP application cluster looks like (vs a HANA cluster)

| Aspect | HANA cluster (today) | Application cluster (ASCS/ERS) |
|--------|----------------------|--------------------------------|
| Resource agents | SAPHana/SAPHanaController, SAPHanaTopology, SAPStartSrv (ANGI) | SAPInstance, SAPStartSrv (resource-agents-sap); optional sap-cluster-connector |
| Health command | hdbnsutil -sr_state, SAPHanaSR-showAttr | sapcontrol -nr <N> -function GetProcessList (sapstartsrv colors GREEN/YELLOW/RED/GRAY) |
| Replication | HANA system replication (SR roles per site) | Enqueue replication: ENSA1 (ASCS must follow ERS) vs ENSA2 (independent failover) |
| VIPs | primary/readonly VIPs per site | one VIP per instance group (ASCS, ERS, PAS/AAS, WebDisp) |
| Filesystems | /hana/shared (scale-out), /usr/sap | /sapmnt, /usr/sap/trans, /usr/sap/SID/SYS shared; /usr/sap/SID/ASCS and /usr/sap/SID/ERS on shared storage (SAN/GFS2/NFS, force_unmount=safe on NFS) |
| Constraints | colocation with Promoted clone, avoids-node for majority makers | colocation ASCS/ERS anti-affinity, order: filesystem + sapstartsrv before SAPInstance; ENSA1: ASCS colocation with ERS node (IS_ERS=true) |
| Fencing | standard | standard (+ sapping/sappong services around sapinit) |
| Cluster shapes | scale-up (2 nodes), scale-out (N+M, majority maker) | 2-node (ENSA1 or ENSA2), 3+ node (ENSA2 only), multi-SID, cost-optimized (HANA SR + ASCS/ERS in ONE cluster) |

Key consequence for this tool: a cluster carries a SET of SAP workloads
("sap_hana", "sap_app"), never a single kind - the cost-optimized
architecture is explicitly both.

## Seam added in this change (batch 14, review round 2 follow-up)

1. **`sap_cluster_checks/lib/sap_workloads.py`** - pure detection:
   `detect_workloads(resource_config_text) -> {"sap_hana"|"sap_app"}`
   keyed on `type=SAPHana*` / `type=SAPInstance|SAPStartSrv` agent
   patterns in pcs resource-config output (stable across RHEL 8-10
   renderings; filesystems deliberately do NOT classify - a HANA node
   also mounts /usr/sap).
2. **Rules engine**: `workload_filter` on rules (mirrors
   `topology_filter`; schema updated in the same change). `None`
   (unset) = all workloads = every existing HANA rule keeps running
   unchanged on every cluster. `set_detected_workloads()` /
   `_detected_workloads` on the engine, cleared by `reset_run_state`.
   An EMPTY detected set never filters (a plain cluster, or detection
   not yet run, keeps behavior identical).
3. **Gates**: `sap_hana_workload` and `sap_app_workload` registered in
   the gate registry (late-binding like `hana_installed`) - future
   ASCS/ERS rules gate on them in the dispatch manifest.
4. **Wiring**: `post_config_phase1` derives workloads from the
   P3-cached resource configuration (no new subprocesses, works live
   and offline) and sets them on the check object and the engine.

## Why the rest of the architecture is already extension-friendly

- **Rules are data** (YAML: source_definitions -> parser ->
  validation_logic). A new ASCS/ERS check is a new CHK_*.yaml plus a
  dispatch-manifest entry - no engine change. The replay harness
  (SAP_HC_RECORD) captures the corpus for it the same way.
- **Collection is generic**: the executor (ssh/local/ansible/sosreport),
  the preflight caching, the failover and archive-fallback paths,
  access discovery, hostname validation and secret redaction are all
  workload-agnostic.
- **ConfigExtractor/CIBParser** parse resource lines generically; the
  classification heads (which map a resource to a meaning) are where
  SAPInstance awareness gets added (see roadmap step 2).
- **Report** renders from ClusterReportData; new sections are additive
  (the workload kind will need a heading, see step 6).

## Roadmap for full ASCS/ERS support

1. **Fixtures**: capture an ASCS/ERS cluster (2-node ENSA2 and, if
   possible, ENSA1 + cost-optimized) - sosreports plus an SSH replay
   corpus. No step below should be merged without them
   (fixture-driven discipline, negative paths included).
2. **Discovery**: extend config extraction to classify SAPInstance
   resources (InstanceName profile pattern `<SID>_<TYPE><NR>_<host>` -
   the profile name encodes ASCS/ERS/PAS/AAS/WebDisp - plus IS_ERS),
   per-instance VIPs, and the shared filesystems (/sapmnt, trans, SYS,
   ASCS/ERS instance dirs, force_unmount=safe on NFS). Multi-SID: do
   NOT repeat the single-value field mistake (C13) - collect instances
   as a list keyed by SID+instance number.
3. **First rule set** (each YAML-only, `workload_filter: sap_app`):
   - CHK_APP_INSTANCES: SAPInstance resources present and Started
     (per instance: ASCS, ERS; IS_ERS=true on ERS)
   - CHK_APP_SAPSTARTSRV: SAPStartSrv precedes SAPInstance in the
     group (order constraint), no recurring monitor on SAPStartSrv
   - CHK_APP_CONSTRAINTS: group-internal order (filesystem ->
     sapstartsrv -> SAPInstance), no colocation of ASCS and ERS on one
     node (both ENSA generations); ENSA1: ASCS-with-ERS colocation
     constraint present (IS_ERS story)
   - CHK_APP_ENSA: detect ENSA1 vs ENSA2 (ENSA2 = no follow
     colocation; report which, warn if 3+ nodes with ENSA1 semantics)
   - CHK_APP_FILESYSTEMS: shared dirs cluster-managed (Filesystem
     resources or documented pre-mounted), HA-LVM/gfs2/nfs sanity
   - CHK_APP_HEALTH: sapcontrol GetProcessList per instance, GREEN and
     YELLOW are OK; RED/GRAY must match the cluster view (resource
     states should NOT disagree - a Started resource with RED sapstartsrv is a finding)
   - CHK_APP_VIP: one IPaddr2 per instance group, must start with its
     group
   - Stamp HANA rules `workload_filter: sap_hana` only once app rules
     exist (before that it is pure noise; after, it keeps the report
     honest on pure-app clusters).
4. **Multi-SID**: checks iterate over instance lists; report groups
   per SID.
5. **Cost-optimized**: both workloads in one cluster - the workload set
   already models it; ensure the HANA checks and app checks do not
   fight over `hana_nodes_only` semantics (app nodes are HANA-excluded
   nodes in mixed clusters - reuse that classification).
6. **Report**: workload-aware headings (SAP HANA / SAP Application
   / both), ENSA generation line, per-instance status table.
7. **Install guide**: resource-agents-sap (>= 4.15.1 for
   SAPStartSrv - simple mount configurations require it),
   sap-cluster-connector note, sapping/sappong; the guide machinery
   (evaluate_install_steps) stays, only the step list grows a
   workload-aware branch.

## Explicitly out of scope for the seam change

- No new checks shipped (needs fixtures first - see step 1).
- No renaming of the HANA-shaped internals (`_hana_resource_state`,
  `_hana_installed`, HanaStatusMixin): they are the legacy workload's
  state and the gates already wrap them; renaming is a mechanical
  follow-up once app support lands, not a prerequisite.
