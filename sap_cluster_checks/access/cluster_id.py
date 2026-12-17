"""Cluster identity helpers (multi-cluster work instruction, 2026-12-17).

The plain cluster_name must not be the unique key anywhere - two
same-named clusters would overwrite each other in maps, logs and
report filenames. Every discovered cluster gets a stable cluster_id
(``{cluster_name}-{hash8}`` over the configured membership); saved
configs are keyed by it, ``-C`` accepts it, and report filenames carry
it as the ``_hc_{hash8}`` suffix so every report file names its
cluster unambiguously.

This module deliberately imports nothing from the package: it sits at
the bottom of the dependency graph (models and the discovery mixins
pull it in from module level, and lib/__init__ imports the discovery
mixins indirectly - a models-level home created a circular import).
"""

import hashlib
from typing import Dict, List, Tuple


def cluster_id_for(cluster_name: str, nodes, salt: str = "") -> str:
    """Stable internal ID for a discovered cluster.

    The ID is ``{cluster_name}-{hash8}`` over the cluster's configured
    membership (the corosync nodelist / member nodes): stable across
    discovery seeds and re-runs, and same-named clusters with different
    node sets get different IDs. The node set a cluster was CONFIGURED
    with is the identity - not whichever sosreports happen to be
    present.

    salt disambiguates the pathological case of two same-named clusters
    with IDENTICAL member names (two labs, both naming their nodes
    node1/node2): discovery then salts the ID with the corosync
    authkey fingerprint, which differs between clusters.
    """
    if isinstance(nodes, dict):
        nodes = list(nodes)
    # deduplicate: corosync nodelist parses can repeat a node (the
    # seed archive's own list plus a matched peer); the ID is over the
    # SET of members, so a duplicate must not change it
    members = sorted(set(str(n) for n in (nodes or [])))
    material = f"{cluster_name}|{','.join(members)}|{salt}".encode("utf-8", "replace")
    return f"{cluster_name}-{hashlib.sha256(material).hexdigest()[:8]}"


def resolve_cluster_key(clusters: Dict[str, dict], name_or_id: str):
    """Resolve a user-supplied cluster reference to its dict key.

    Accepts the cluster_id (exact key) or the cluster_name. Returns the
    key, ``None`` when nothing matches, or the string ``"ambiguous"``
    when several clusters share the name - the caller must then demand
    the unique cluster_id (multi-cluster work instruction: fail-fast,
    no first-match fallback).
    """
    if not name_or_id or not isinstance(clusters, dict):
        return None
    if name_or_id in clusters:
        return name_or_id
    matches = [
        key
        for key, info in clusters.items()
        if isinstance(info, dict) and info.get("cluster_name", key) == name_or_id
    ]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        return "ambiguous"
    return None


def migrate_cluster_keys(clusters) -> Dict[str, dict]:
    """Re-key legacy name-keyed cluster entries by cluster_id.

    Runs in AccessConfig.__post_init__, the single choke point for both
    the YAML load (AccessConfig(**data)) and fresh construction.
    Entries already carrying a cluster_id keep their key; legacy
    name-keyed entries get an ID generated from name + member nodes and
    carry cluster_name/cluster_id fields from then on.
    """
    if not isinstance(clusters, dict) or not clusters:
        return clusters or {}
    out: Dict[str, dict] = {}
    for key, info in clusters.items():
        if not isinstance(info, dict):
            out[key] = info
            continue
        cluster_id = info.get("cluster_id")
        if not cluster_id:
            name = info.get("cluster_name", key)
            nodes = info.get("nodes") or []
            cluster_id = cluster_id_for(name, nodes)
            info.setdefault("cluster_name", name)
        info.setdefault("cluster_id", cluster_id)
        out[info["cluster_id"]] = info
    return out


def cluster_members(nodes) -> List[str]:
    """Member-node list from a cluster entry's 'nodes' field (list or
    legacy dict shape)."""
    if isinstance(nodes, dict):
        return list(nodes)
    return list(nodes or [])


def report_file_identity(clusters) -> Tuple[str, str]:
    """(cluster_name, cluster_id) of the run's single cluster entry.

    A run analyzes exactly one cluster (multi-cluster work instruction
    2026-12-17), so the single entry decides the report filenames.
    A '(unknown)' entry is used only when it is the only one (the old
    first_cluster_name skipped it for display purposes). Returns
    ("(unknown)", None) when the config carries no cluster.
    """
    if not isinstance(clusters, dict) or not clusters:
        return ("(unknown)", None)
    entries = [
        (info.get("cluster_name") or key, info.get("cluster_id") or key)
        for key, info in clusters.items()
        if isinstance(info, dict)
    ]
    if not entries:
        return ("(unknown)", None)
    named = [e for e in entries if e[0] != "(unknown)"]
    return named[0] if named else entries[0]


def id_suffix(cluster_id: str) -> str:
    """The ``_hc_{hash8}`` filename suffix for a cluster_id.

    Report filenames always carry the ID (user decision 2026-12-17):
    ``20261217_121056_hana2_hc_1a2b3c4d.yaml`` names its cluster even
    when another cluster shares the name. Empty for IDs without a hash
    segment.
    """
    if not cluster_id or "-" not in cluster_id:
        return ""
    return f"_hc_{cluster_id.rsplit('-', 1)[-1]}"
