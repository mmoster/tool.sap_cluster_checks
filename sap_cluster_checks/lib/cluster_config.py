"""Cluster configuration extraction: pcs/CIB-based HANA, stonith, and
constraint settings plus per-node hardware, ordered by the node's
preferred access method (live SSH first)."""

from datetime import datetime

from .config_extractor import ConfigExtractor


def extract_cluster_config(check, cluster_name: str = None) -> dict:
    """
    Extract detailed cluster configuration using ConfigExtractor.

    Uses the appropriate extraction method based on access method:
    - SOSreport: parse pcs_config file directly
    - SSH offline: run pcs -f cib.xml config remotely
    - Running cluster: run pcs config

    Args:
        cluster_name: Cluster name for finding config

    Returns:
        Dict with extracted configuration merged with existing cluster_config
    """
    extracted = {}

    # Collect node hardware (CPU count, RAM, IP) from every node that
    # has an SOSreport - the config extractor below only reads the
    # first node's archive, hardware is per node. Collected into a
    # separate dict because `extracted` is replaced wholesale below.
    node_hardware = {}
    if check.access_config:
        try:
            from .node_hardware import collect_from_sosreport
        except ImportError:
            collect_from_sosreport = None
        if collect_from_sosreport is not None:
            for node_name, node_info in (check.access_config.nodes or {}).items():
                sos_path = node_info.get("sosreport_path")
                if not sos_path:
                    continue
                hardware = collect_from_sosreport(sos_path)
                if hardware:
                    node_hardware[node_name] = hardware

    # Find source for extraction
    if check.access_config:
        # Get first node's info to determine access method
        nodes = check.access_config.nodes or {}
        for node_name, node_info in nodes.items():
            # Try SOSreport first
            sos_path = node_info.get("sosreport_path")
            if sos_path:
                check._debug_print(f"Extracting config from SOSreport: {sos_path}")
                extractor = ConfigExtractor.from_sosreport(sos_path)
                if extractor:
                    extracted = extractor.get_config()
                    # Write config YAML for reference
                    config_ts = datetime.now().strftime("%Y%m%d_%H%M%S")
                    config_yaml = (
                        check.config_dir / f"{config_ts}_{cluster_name or 'cluster'}_config.yaml"
                    )
                    try:
                        extractor.write_yaml(str(config_yaml))
                        check._debug_print(f"Config written to: {config_yaml}")
                    except Exception as e:
                        check._debug_print(f"Failed to write config YAML: {e}")
                    break

            # Try SSH method if no SOSreport
            method = node_info.get("preferred_method")
            if method == "ssh":
                user = node_info.get("ssh_user", "root")
                # Check if cluster is running (from access config or default to trying running first)
                cluster_running = True
                if check.access_config and hasattr(check.access_config, "clusters"):
                    for cinfo in check.access_config.clusters.values():
                        if node_name in cinfo.get("nodes", []):
                            cluster_running = cinfo.get("cluster_running", True)
                            break

                if cluster_running:
                    check._debug_print(
                        f"Extracting config from running cluster via SSH: {node_name}"
                    )
                    extractor = ConfigExtractor.from_running_cluster(node_name, user)
                    # If running cluster extraction fails, try offline
                    if not extractor:
                        check._debug_print(
                            f"Running cluster extraction failed, trying offline: {node_name}"
                        )
                        extractor = ConfigExtractor.from_ssh_offline(node_name, user)
                else:
                    check._debug_print(
                        f"Extracting config from offline cluster via SSH: {node_name}"
                    )
                    extractor = ConfigExtractor.from_ssh_offline(node_name, user)

                if extractor:
                    extracted = extractor.get_config()
                    config_ts = datetime.now().strftime("%Y%m%d_%H%M%S")
                    config_yaml = (
                        check.config_dir / f"{config_ts}_{cluster_name or 'cluster'}_config.yaml"
                    )
                    try:
                        extractor.write_yaml(str(config_yaml))
                        check._debug_print(f"Config written to: {config_yaml}")
                    except Exception as e:
                        check._debug_print(f"Failed to write config YAML: {e}")
                    break

    # Return sap_hana section merged with other relevant fields
    result = {}
    if extracted:
        hana = extracted.get("sap_hana", {})
        stonith = extracted.get("stonith", {})
        constraints = extracted.get("constraints", {})
        cluster = extracted.get("cluster", {})

        # Cluster/system info
        result["rhel_version"] = cluster.get("rhel_version")
        result["pacemaker_version"] = cluster.get("pacemaker_version")

        # SAP HANA config
        result["sid"] = hana.get("sid")
        result["instance_number"] = hana.get("instance_number")
        result["virtual_ip"] = hana.get("virtual_ip")
        result["secondary_vip"] = hana.get("secondary_vip")
        result["vip_resource"] = hana.get("vip_resource")
        result["secondary_vip_resource"] = hana.get("secondary_vip_resource")

        # HA parameters
        result["prefer_site_takeover"] = hana.get("prefer_site_takeover")
        result["automated_register"] = hana.get("automated_register")
        result["duplicate_primary_timeout"] = hana.get("duplicate_primary_timeout")
        result["clone_max"] = hana.get("clone_max")

        # Resource info
        result["resource_type"] = hana.get("resource_type")
        result["resource_name"] = hana.get("resource_name")
        if hana.get("topology"):
            result["topology_resource"] = hana["topology"].get("resource_name")

        # STONITH
        result["stonith_device"] = stonith.get("device")
        result["stonith_params"] = {
            "pcmk_host_map": stonith.get("pcmk_host_map", ""),
            "ssl": stonith.get("ssl", ""),
            "ssl_insecure": stonith.get("ssl_insecure", ""),
        }

        # Majority maker(s) - plural data-faithful (review round 2, C13);
        # consumers filter by cluster membership before reporting
        if constraints.get("majority_maker"):
            result["majority_maker"] = constraints["majority_maker"]
        if constraints.get("majority_makers"):
            result["majority_makers"] = constraints["majority_makers"]

    # Per-node hardware (collected separately above - not part of the
    # ConfigExtractor output). Union: live hardware from the discovery
    # cluster entry (ssh-reachable nodes, includes the primary IP)
    # wins per node; the archive fills unreachable nodes.
    live_hw = {}
    if check.access_config:
        for cinfo in (getattr(check.access_config, "clusters", {}) or {}).values():
            if cinfo.get("node_hardware"):
                live_hw.update(cinfo["node_hardware"])
    merged_hw = {**node_hardware, **live_hw}
    if merged_hw:
        result["node_hardware"] = merged_hw

    return result
