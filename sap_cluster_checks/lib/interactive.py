"""
Interactive startup and usage scanning functions for SAP Pacemaker Cluster Health Check.

This module contains functions for:
- Interactive startup menus
- Resource scanning (SOSreports, inventory files, etc.)
- Usage help display
"""

import os
from pathlib import Path

import yaml

from ..access.sosreport_discovery import read_cluster_name_from_sosreport
from .utils import prompt_choice, scan_for_resources, extract_sosreports_parallel
from .installation import print_guide, print_suggestions
import logging

logger = logging.getLogger(__name__)
# Input values recognized as a request for troubleshooting tips
_SUGGEST_INPUTS = {"t", "tips", "suggest", "suggestion", "--suggest"}


def _show_suggest_tips(config_path: Path):
    """Show suggestion tips based on last run status, or explain why none are available."""
    config_dir = config_path.parent
    status_file = config_dir / "last_run_status.yaml"

    if not status_file.exists():
        print("\nNo previous health check run found.")
        print("Run a health check first, then tips will show suggestions for failing steps.")
        print("\nYou can also get tips for a specific step:")
        print("  ./sap_cluster_checks.py --suggest config")
        print("  ./sap_cluster_checks.py --suggest pacemaker")
        print("  ./sap_cluster_checks.py --suggest sap")
        print("  ./sap_cluster_checks.py --suggest all")
        return

    try:
        with open(status_file, "r", encoding="utf-8") as f:
            status = yaml.safe_load(f) or {}
    except Exception as e:  # noqa: BLE001 - E1-Rest: reason kept
        print(f"\nCould not read last run status: {e}")
        return

    # R-11 (re-review 2026-12-17): a top-level LIST in the status file
    # crashed with AttributeError - it must degrade to the unreadable
    # branch like every other malformed shape
    if not isinstance(status, dict):
        print(f"\nLast run status is malformed (a {type(status).__name__}, not a mapping) -")
        print("  rerun the health check to regenerate it.")
        return

    failed_steps = status.get("failed_steps", [])
    if not failed_steps:
        print("\nAll steps passed in the last run - no troubleshooting suggestions needed.")
        print("\nFor general tips, run: ./sap_cluster_checks.py --suggest all")
        return

    step = failed_steps[0]
    print(f"\nFirst failing step: {step}")
    if len(failed_steps) > 1:
        others = ", ".join(failed_steps[1:])
        print(f"Other failing steps: {others}")
    print()

    # Determine RHEL major version for documentation URLs
    rhel_major = 9
    try:
        access_config = config_dir / "cluster_access_config.yaml"
        if access_config.exists():
            with open(access_config, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            for node_info in (data.get("nodes") or {}).values():
                v = node_info.get("rhel_major")
                if v:
                    rhel_major = int(v)
                    break
    except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
        logger.debug("parsing RHEL major from config failed: %s", e)
    print_suggestions(step, rhel_major)


# One implementation for discovery and startup (review plan V3): the
# name stays importable from here for existing callers
get_cluster_name_from_sosreport = read_cluster_name_from_sosreport


def group_nodes_by_cluster(existing_nodes: list, nodes_config: dict, clusters_config: dict) -> dict:
    """Pure-ish: group known nodes by cluster name.

    SOSreport-detected cluster names win; then configured clusters
    absorb their nodes; nodes in neither bucket land in "(unknown)".
    Returns {cluster_name: sorted list of node names}.
    """
    # Try to detect cluster names from SOSreports for nodes in "(unknown)" cluster
    # or nodes that have sosreport_path but aren't in any known cluster
    detected_clusters = {}  # node -> cluster_name
    for node_name in existing_nodes:
        node_info = nodes_config.get(node_name, {})
        sosreport_path = node_info.get("sosreport_path")
        if sosreport_path and Path(sosreport_path).exists():
            cluster_name = get_cluster_name_from_sosreport(sosreport_path)
            if cluster_name:
                detected_clusters[node_name] = cluster_name

    cluster_node_map = {}  # cluster_name -> list of nodes from existing_nodes
    unassigned_nodes = set(existing_nodes)

    # First, use detected clusters from SOSreports
    for node_name, cluster_name in detected_clusters.items():
        if cluster_name not in cluster_node_map:
            cluster_node_map[cluster_name] = []
        if node_name not in cluster_node_map[cluster_name]:
            cluster_node_map[cluster_name].append(node_name)
        unassigned_nodes.discard(node_name)

    # Then, use clusters from config for remaining nodes
    for cname, cinfo in clusters_config.items():
        if cname == "(unknown)":
            continue  # Skip the unknown cluster from config, we'll handle unassigned nodes later
        cluster_nodes = set(cinfo.get("nodes", []))
        matching_nodes = cluster_nodes & unassigned_nodes
        if matching_nodes:
            if cname not in cluster_node_map:
                cluster_node_map[cname] = []
            cluster_node_map[cname].extend(sorted(matching_nodes))
            unassigned_nodes -= matching_nodes

    # Sort node lists
    for cname in cluster_node_map:
        cluster_node_map[cname] = sorted(cluster_node_map[cname])

    # Add unassigned nodes as "(unknown)" cluster if any
    if unassigned_nodes:
        cluster_node_map["(unknown)"] = sorted(unassigned_nodes)

    return cluster_node_map


def _startup_prompt():
    """The startup menu read: EOF/Ctrl-C cancels the startup (the
    callers return the (None, False) quit). M1.12/M1.8 (five-pillar
    review): three hand-synced copies of this try/except existed; the
    read itself is the shared prompt_choice (lib/utils)."""
    response = prompt_choice("\nYour choice: ", cancel_note="\n")
    return response.lower() if response is not None else None


def _startup_delete_config(config_path: Path) -> tuple:
    """The [d] choice: delete the saved config and abort the startup.
    M1.12: two verbatim copies existed across the menu variants."""
    if config_path.exists():
        config_path.unlink()
        print(f"Deleted: {config_path}")
    print("Configuration deleted. Run again to start fresh.")
    return None, False


# THE startup choice tables (M2: interactive, five-pillar review): the
# three menu variants (multi-cluster, first-run, single-cluster) kept
# three hand-synced if-ladders; each handler exists once and only the
# tables differ. Mirrors the post-run menu's _MENU_HANDLERS (menu.py).
_UNHANDLED = object()  # row result: fall through to the next table row
_REPRINT = object()  # first-run loop: re-show the menu
_ANY = object()  # table wildcard: matches any answer


class _StartupMenu:
    """Humble context for one startup-menu answer."""

    def __init__(self, response, config_path, existing_nodes, cluster_list, cluster_node_map):
        self.response = response
        self.config_path = config_path
        self.existing_nodes = existing_nodes
        self.cluster_list = cluster_list
        self.cluster_node_map = cluster_node_map


def _choice_quit(menu):
    """[q]: the shared exit."""
    print("Exiting.")
    return None, False


def _choice_delete(menu):
    """[d]: delete the saved config and abort."""
    return _startup_delete_config(menu.config_path)


def _choice_local(menu):
    """[l] / first-run default: run on this cluster node."""
    return ["local"], True


def _choice_suggest(menu):
    """[t/s/...]: show the troubleshooting tips and stop."""
    _show_suggest_tips(menu.config_path)
    return None, False


def _choice_existing_nodes(menu):
    """[a] / [Enter] with a saved config: keep the existing nodes."""
    return menu.existing_nodes, True


def _choice_named_nodes(menu):
    """[nodes]: free-form node names (the tables only route non-empty
    answers here - the empty answer has its own row - so split()
    always yields at least one name)."""
    return menu.response.split(), True


def _choice_cluster_number(menu):
    """[1-N] multi-cluster selection; _UNHANDLED falls through to the
    node-names row when the answer is not a number."""
    try:
        choice = int(menu.response)
    except ValueError:
        return _UNHANDLED
    if 1 <= choice <= len(menu.cluster_list):
        selected_cluster = menu.cluster_list[choice - 1]
        selected_nodes = menu.cluster_node_map[selected_cluster]
        print(f"Selected cluster: {selected_cluster}")
        print(f"Nodes: {', '.join(selected_nodes)}")
        return selected_nodes, True
    print(f"Invalid choice. Enter 1-{len(menu.cluster_list)}.")
    return None, False


def _choice_guide(menu):
    """[g]: show the usage guide, then re-show the first-run menu."""
    print_guide()
    print()
    print("-" * 63)
    return _REPRINT


def _apply_startup_table(table, menu):
    """THE startup dispatch: try each (keys, handler) row in order; a
    handler may return _UNHANDLED to fall through (cluster numbers)."""
    for keys, handler in table:
        if keys is _ANY or menu.response in keys:
            result = handler(menu)
            if result is not _UNHANDLED:
                return result
    return None, False


_MULTI_CLUSTER_TABLE = (
    (("q",), _choice_quit),
    (("d",), _choice_delete),
    (("l",), _choice_local),
    (tuple(_SUGGEST_INPUTS), _choice_suggest),
    (("a", ""), _choice_existing_nodes),
    (_ANY, _choice_cluster_number),
    (_ANY, _choice_named_nodes),
)

_FIRST_RUN_TABLE = (
    (("g",), _choice_guide),
    (tuple(_SUGGEST_INPUTS), _choice_suggest),
    (("q",), _choice_quit),
    (("",), _choice_local),
    (_ANY, _choice_named_nodes),
)

_SINGLE_CLUSTER_TABLE = (
    (("q",), _choice_quit),
    (("d",), _choice_delete),
    (("l",), _choice_local),
    (tuple(_SUGGEST_INPUTS), _choice_suggest),
    (("",), _choice_existing_nodes),
    (_ANY, _choice_named_nodes),
)


def interactive_startup(config_path: Path) -> tuple:
    """
    Interactive startup when no arguments provided.
    Shows quick guide and asks user to confirm nodes or specify different ones.
    Returns: (nodes_list, should_continue)
    """
    print("""
╔═══════════════════════════════════════════════════════════════╗
║       SAP Pacemaker Cluster Health Check Tool                 ║
║       Red Hat Enterprise Linux (RHEL 8/9/10)                  ║
╠───────────────────────────────────────────────────────────────╣
║  -h help | -i install guide | -G usage guide | --suggest tips ║
╚═══════════════════════════════════════════════════════════════╝

QUICK START
-----------
This tool checks SAP HANA Pacemaker cluster health by:
  1. Discovering cluster nodes (via SSH, Ansible, or SOSreports)
  2. Running health checks on cluster configuration
  3. Validating Pacemaker/Corosync settings
  4. Checking SAP HANA System Replication status
  5. Generating a detailed report

USAGE EXAMPLES
--------------
  ./sap_cluster_checks.py hana01 hana02    Check specific nodes
  ./sap_cluster_checks.py -s /path/sos     Analyze SOSreports
  ./sap_cluster_checks.py -i               Show installation guide
  ./sap_cluster_checks.py -G               Show full usage guide
""")

    # Check for existing configuration
    existing_nodes = []
    clusters_config = {}
    nodes_config = {}
    config = {}
    if config_path.exists():
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                config = yaml.safe_load(f) or {}
            existing_nodes = list(config.get("nodes", {}).keys())
            clusters_config = config.get("clusters", {})
            nodes_config = config.get("nodes", {})
        except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
            logger.debug("loading saved scan config failed: %s", e)
    # Group nodes by cluster (SOSreport-detected clusters first, then
    # configured clusters; leftovers land in "(unknown)")
    cluster_node_map = group_nodes_by_cluster(existing_nodes, nodes_config, clusters_config)

    print("-" * 63)
    if existing_nodes:
        print("EXISTING CONFIGURATION FOUND")

        # Check if we have multiple clusters or need cluster selection
        if len(cluster_node_map) > 1 or (
            len(cluster_node_map) == 1 and "(unknown)" in cluster_node_map
        ):
            # Multiple clusters or unknown cluster - show selection menu
            print()
            print("  Detected clusters and their nodes:")
            cluster_list = sorted([c for c in cluster_node_map if c != "(unknown)"])
            if "(unknown)" in cluster_node_map:
                cluster_list.append("(unknown)")

            for idx, cname in enumerate(cluster_list, 1):
                nodes_in_cluster = cluster_node_map[cname]
                print(f"    [{idx}] {cname}")
                print(f"        Nodes: {', '.join(nodes_in_cluster)}")
            print()
            print("Options:")
            print("  [1-N]       Select a cluster by number")
            print("  [a]         Continue with all nodes")
            print("  [l]         Run in local mode (on this cluster node)")
            print("  [t]         Show troubleshooting tips (--suggest)")
            print("  [nodes]     Enter different node names (space-separated)")
            print("  [d]         Delete reports and start fresh")
            print("  [q]         Quit")
            print("-" * 63)

            response = _startup_prompt()
            if response is None:
                return None, False

            menu = _StartupMenu(
                response, config_path, existing_nodes, cluster_list, cluster_node_map
            )
            return _apply_startup_table(_MULTI_CLUSTER_TABLE, menu)

        # Single known cluster
        cluster_name = list(cluster_node_map.keys())[0] if cluster_node_map else None
        if cluster_name:
            print(f"  Cluster: {cluster_name}")
        print(f"  Nodes:   {', '.join(sorted(existing_nodes))}")
        print()
        print("Options:")
        print("  [Enter]     Continue with these nodes")
        print("  [l]         Run in local mode (on this cluster node)")
        print("  [t]         Show troubleshooting tips (--suggest)")
        print("  [nodes]     Enter different node names (space-separated)")
        print("  [d]         Delete reports and start fresh")
        print("  [q]         Quit")
    else:
        # No existing configuration - first run, offer usage guide
        while True:
            print("NO EXISTING CONFIGURATION")
            print()
            print("Options:")
            print("  [Enter]     Run in local mode (on this cluster node)  [default]")
            print("  [nodes]     Enter node names to check (space-separated)")
            print("  [t]         Show troubleshooting tips (--suggest)")
            print("  [g]         Show usage guide (-G)")
            print("  [q]         Quit")
            print("-" * 63)

            response = _startup_prompt()
            if response is None:
                return None, False

            menu = _StartupMenu(response, config_path, existing_nodes, None, {})
            result = _apply_startup_table(_FIRST_RUN_TABLE, menu)
            if result is _REPRINT:
                continue
            return result

    # Shared handling for single-cluster case (existing config, single cluster)
    print("-" * 63)

    response = _startup_prompt()
    if response is None:
        return None, False

    menu = _StartupMenu(response, config_path, existing_nodes, None, {})
    return _apply_startup_table(_SINGLE_CLUSTER_TABLE, menu)


def _prompt_hosts():
    """THE free-form hostname prompt (M2, five-pillar review): the [d]
    fallback and the [n] choice kept two hand-synced copies."""
    hosts = prompt_choice("  Enter hostnames (space-separated): ")
    if hosts:
        return {"action": "hosts", "hosts": hosts.split()}
    return None


def _delete_with_confirm(resources: dict) -> bool:
    """THE [d] delete path (E6, review round 2): confirm like the
    post-run menu's delete option, then remove former results, config
    files and PDFs. Returns True when deleted, False when cancelled."""
    to_delete = resources["former_results"] + resources["config_files"] + resources["pdf_reports"]
    confirm = prompt_choice(f"\n  Delete {len(to_delete)} result/config/PDF file(s)? [y/N]: ")
    if confirm is None or confirm.lower() not in ("y", "yes"):
        return False

    print("\n  Deleting former results and config...")
    deleted = 0
    for f in to_delete:
        try:
            os.remove(f)
            print(f"    Deleted: {os.path.basename(f)}")
            deleted += 1
        except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
            print(f"    Failed to delete {f}: {e}")
    print(f"  Deleted {deleted} file(s).\n")
    return True


def _best_startup_action(
    resources: dict, n_extracted: int, n_compressed: int, has_inventory: bool, n_inventory: int
):
    """THE continue-with-best-resource pick after [d] (M2, five-pillar
    review): extracted sosreports, then compressed (extract first),
    then inventory/hosts file, then the hostname prompt."""
    if n_extracted > 0:
        sos_dir = os.path.dirname(resources["sosreports_extracted"][0])
        print(f"  Continuing with sosreports in {sos_dir}...")
        return {"action": "sosreport", "sosreport_dir": sos_dir}
    if n_compressed > 0:
        # Extract and analyze
        extracted = extract_sosreports_parallel(resources["sosreports_compressed"])
        if extracted:
            sos_dir = os.path.dirname(extracted[0])
            print(f"  Continuing with extracted sosreports in {sos_dir}...")
            return {"action": "sosreport", "sosreport_dir": sos_dir}
    if has_inventory:
        inv_file = (
            resources["inventory_files"][0] if n_inventory > 0 else resources["hosts_files"][0]
        )
        print(f"  Continuing with inventory file {inv_file}...")
        return {"action": "hosts_file", "hosts_file": inv_file}
    # No resources found, ask for hostnames
    return _prompt_hosts()


def run_usage_scan(base_dir: str = None, seed_hosts: list = None):
    """
    Run the usage scan mode: find resources, present options, and help user get started.

    Args:
        base_dir: Base directory to scan for resources (default: current directory)
        seed_hosts: Hostnames provided on CLI (used as seed node for SOSreport fetch)
    """
    # Use specified base directory or current directory
    scan_dir = base_dir if base_dir else "."

    # Check if specified directory exists
    if base_dir and not os.path.exists(base_dir):
        print(f"\n  Directory not found: {base_dir}")
        print("  Creating directory...")
        try:
            os.makedirs(base_dir, exist_ok=True)
        except Exception as e:
            print(f"  Error creating directory: {e}")
            return None

    print(f"\n{'=' * 63}")
    print(" Scanning for resources...")
    print(f"{'=' * 63}")
    print(f"  Base directory: {os.path.abspath(scan_dir)}")

    # Scan for resources
    resources = scan_for_resources(scan_dir)

    # Count what we found
    n_compressed = len(resources["sosreports_compressed"])
    n_extracted = len(resources["sosreports_extracted"])
    n_inventory = len(resources["inventory_files"])
    n_hosts = len(resources["hosts_files"])
    n_results = len(resources["former_results"])
    n_config = len(resources["config_files"])
    n_pdf = len(resources["pdf_reports"])

    has_sosreports = n_compressed > 0 or n_extracted > 0
    has_inventory = n_inventory > 0 or n_hosts > 0
    has_former = n_results > 0 or n_config > 0

    # Print summary
    print("\n" + "-" * 63)
    print(" Found Resources")
    print("-" * 63)

    if n_compressed > 0:
        print(f"  SOSreports (compressed):  {n_compressed}")
        for f in resources["sosreports_compressed"][:5]:
            print(f"    - {os.path.basename(f)}")
        if n_compressed > 5:
            print(f"    ... and {n_compressed - 5} more")

    if n_extracted > 0:
        print(f"  SOSreports (extracted):   {n_extracted}")
        for f in resources["sosreports_extracted"][:5]:
            print(f"    - {os.path.basename(f)}")
        if n_extracted > 5:
            print(f"    ... and {n_extracted - 5} more")

    if n_inventory > 0:
        print(f"  Inventory files:          {n_inventory}")
        for f in resources["inventory_files"][:3]:
            print(f"    - {f}")

    if n_hosts > 0:
        print(f"  Hosts files:              {n_hosts}")
        for f in resources["hosts_files"][:3]:
            print(f"    - {f}")

    if n_results > 0:
        print(f"  Former results:           {n_results}")
        for f in sorted(resources["former_results"], reverse=True)[:3]:
            print(f"    - {os.path.basename(f)}")

    if n_pdf > 0:
        print(f"  PDF reports:              {n_pdf}")

    if n_config > 0:
        print(f"  Config files:             {n_config}")

    if not (has_sosreports or has_inventory or has_former):
        print("  (No resources found in this directory)")

    # Present options based on what was found
    print("\n" + "-" * 63)
    print(" Options")
    print("-" * 63)

    options = []

    if has_former:
        options.append(("d", "Delete former results and config, then run health check"))
        options.append(("c", "Continue with existing configuration"))

    if n_compressed > 0:
        options.append(("e", f"Extract {n_compressed} compressed sosreports and analyze"))

    if n_extracted > 0 or n_compressed > 0:
        sos_dir = (
            os.path.dirname(resources["sosreports_extracted"][0])
            if n_extracted > 0
            else os.path.dirname(resources["sosreports_compressed"][0])
        )
        options.append(("s", f"Analyze sosreports in {sos_dir}"))

    if has_inventory:
        inv_file = (
            resources["inventory_files"][0] if n_inventory > 0 else resources["hosts_files"][0]
        )
        options.append(("i", f"Use inventory/hosts file: {inv_file}"))

    # Always offer the option to fetch SOSreports from a cluster
    if seed_hosts:
        options.append(
            (
                "f",
                f"Fetch SOSreports from cluster (using {seed_hosts[0]} to discover all nodes)",
            )
        )
    else:
        options.append(("f", "Fetch SOSreports from cluster (enter one node to discover all)"))
    options.append(("n", "Enter hostnames manually"))
    options.append(("l", "Run locally (on this cluster node)"))
    options.append(("h", "Show help and examples"))
    options.append(("q", "Quit"))

    for key, desc in options:
        print(f"  [{key}] {desc}")

    print("-" * 63)

    try:
        choice = input("\n  Your choice: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print("\n  Cancelled.")
        return None

    if choice == "q":
        print("  Exiting.")
        return None

    if choice == "h":
        print_usage_help()
        return None

    if choice == "d":
        # Delete former results and continue - with the SAME kind of
        # confirmation the post-run menu's delete option has (E6,
        # review round 2): 'd' used to delete every saved result,
        # config and PDF immediately, no prompt.
        if not _delete_with_confirm(resources):
            print("  Cancelled - keeping existing files.")
            # Behave like the 'c' (continue) choice from here
            if n_config > 0:
                config_dir = os.path.dirname(resources["config_files"][0])
                return {"action": "continue", "config_dir": config_dir}
            return None
        return _best_startup_action(
            resources, n_extracted, n_compressed, has_inventory, n_inventory
        )

    if choice == "c":
        # Continue with existing config
        if n_config > 0:
            config_dir = os.path.dirname(resources["config_files"][0])
            return {"action": "continue", "config_dir": config_dir}
        print("  No existing configuration found.")
        return None

    if choice == "e":
        # Extract and analyze sosreports
        extracted = extract_sosreports_parallel(resources["sosreports_compressed"])
        if extracted:
            sos_dir = os.path.dirname(extracted[0])
            print(f"\n  Extracted {len(extracted)} sosreports.")
            print("  Run health check with:")
            print(f"    ./sap_cluster_checks.py -s {sos_dir}")
            return {"action": "sosreport", "sosreport_dir": sos_dir}
        print("  No sosreports extracted.")
        return None

    if choice == "s":
        # Analyze sosreports directly
        if n_extracted > 0:
            sos_dir = os.path.dirname(resources["sosreports_extracted"][0])
        else:
            # Extract first
            extracted = extract_sosreports_parallel(resources["sosreports_compressed"])
            sos_dir = os.path.dirname(extracted[0]) if extracted else None

        if sos_dir:
            return {"action": "sosreport", "sosreport_dir": sos_dir}
        print("  No sosreports found to analyze.")
        return None

    if choice == "i":
        # Use inventory file - guarded like its siblings c/e/s (B7: with
        # zero inventory AND zero hosts files this crashed with IndexError)
        if n_inventory > 0:
            inv_file = resources["inventory_files"][0]
        elif resources["hosts_files"]:
            inv_file = resources["hosts_files"][0]
        else:
            print("  No inventory or hosts files found.")
            return None
        return {"action": "hosts_file", "hosts_file": inv_file}

    if choice == "f":
        # Fetch SOSreports from cluster - use seed_hosts from CLI or prompt
        if seed_hosts:
            host = seed_hosts[0]
            print(f"  Using {host} to discover all cluster nodes...")
        else:
            host = prompt_choice(
                "  Enter one cluster node hostname (all nodes will be discovered): "
            )
        if host:
            output_dir = scan_dir if scan_dir != "." else None
            return {
                "action": "fetch_sosreports",
                "seed_node": host,
                "output_dir": output_dir,
            }
        return None

    if choice == "n":
        # Manual hostname entry
        return _prompt_hosts()

    if choice == "l":
        return {"action": "local"}

    print(f"  Unknown option: {choice}")
    return None


def print_usage_help():
    """Print usage help with examples."""
    print("""
===============================================================
 SAP HANA Pacemaker Cluster Health Check - Quick Start Guide
===============================================================

BASIC USAGE:
  ./sap_cluster_checks.py                    # Interactive mode
  ./sap_cluster_checks.py <hostname>         # Check cluster via hostname
  ./sap_cluster_checks.py -s <sosreport_dir> # Analyze sosreports offline

SCANNING FOR RESOURCES (-u):
  ./sap_cluster_checks.py -u

  This scans the current directory and subdirectories for:
  - SOSreport archives (.tar.xz, .tar.gz) - extracts in parallel if needed
  - SOSreport directories (already extracted)
  - Ansible inventory files
  - Hosts files (hosts.txt)
  - Former health check results

  Then presents interactive options to:
  - Delete former results and run health check
  - Continue with existing configuration
  - Extract and analyze sosreports
  - Use found inventory/hosts files
  - Enter hostnames manually

COMMON WORKFLOWS:

  1. Analyze SOSreports from a support case:
     # Copy sosreports to a directory
     mkdir sosreports && cd sosreports
     cp /path/to/sosreport-*.tar.xz .

     # Scan and analyze
     ../sap_cluster_checks.py -u
     # Or directly:
     ../sap_cluster_checks.py -s .

  2. Check a live cluster:
     ./sap_cluster_checks.py hana01 hana02
     # Or from a hosts file:
     ./sap_cluster_checks.py -H hosts.txt

  3. Check from a cluster node:
     ./sap_cluster_checks.py --local
     # Or:
     ./sap_cluster_checks.py -l

  4. PDF reports are generated automatically after each health check.

  5. Scheduled daily runs (cron):
     # Non-interactive: no menu, no PDF viewer, never prompts.
     # Prints a changes-since-last-run report (new failures,
     # resolved, new checks after a tool update).
     # /etc/cron.d/sap-hc
     30 6 * * * root sap-hc --cron --no-pdf hana01 2>&1 \\
         | mail -s "SAP HC daily" root
     # Exit codes: 0 healthy, 1 failed checks, 2 install incomplete.
     # Updates are ALWAYS manual: the tool never updates itself and
     # never accesses the network during a run.

MORE OPTIONS:
  ./sap_cluster_checks.py --help     # Full help
  ./sap_cluster_checks.py --guide    # Detailed guide
  ./sap_cluster_checks.py -L         # List health checks
  ./sap_cluster_checks.py --describe # In-tool docs: every check grouped
                                     # by step, plus topics:
                                     #   --describe CHK_<NAME>  one check
                                     #   --describe cron        scheduled runs
                                     #   --describe sosreports  -s/-u/-F/-R
                                     #   --describe update      upgrading
  ./sap_cluster_checks.py --update   # Explicit admin upgrade (git):
                                     #   --update main  newest main state
                                     #   --yes          scripted, no prompt
                                     # Never automatic; the manual fallback
                                     # for v2 deployments: --describe update
""")
