"""
SAP Pacemaker Cluster Health Check - Installation Check Primitives

Reusable functions for checking installation status of cluster components.
Provides make_status_dict() for creating the standard status dictionary template.
"""


def make_status_dict(node: str = None, method: str = None) -> dict:
    """Create the standard installation status dictionary template.

    This template is shared between live checks and SOSreport checks.
    """
    return {
        # Phase 1: Prerequisites
        "subscription_registered": None,
        "repos_enabled": None,
        "firewall_configured": None,
        "packages_installed": None,
        "hacluster_password": None,
        "pcsd_running": None,
        "pcsd_enabled": None,
        # Phase 2: Cluster Creation
        "nodes_authenticated": None,
        "corosync_conf_exists": None,
        "cib_exists": None,
        "cluster_configured": None,
        "corosync_running": None,
        "pacemaker_running": None,
        "cluster_enabled": None,
        "cluster_online": None,
        # Phase 3: Fencing & Resources
        "stonith_enabled": None,
        "stonith_configured": None,
        "stonith_disabled": False,
        "hana_installed": None,
        "hana_resources": None,
        # Details
        "missing_packages": [],
        "missing_repos": [],
        "node": node,
        "method": method,
        "cluster_name": None,
        "cluster_nodes": [],
        "standby_nodes": [],
        "offline_nodes": [],
        # Version info
        "rhel_version": None,
        "pacemaker_version": None,
    }


INSTALL_STEP_KEYS = [
    ("subscription", "subscription_registered"),
    ("repos", "repos_enabled"),
    ("packages", "packages_installed"),
    ("pcsd", "pcsd_running"),
    ("cluster", "cluster_configured"),
    ("stonith", "stonith_configured"),
    ("hana_resources", "hana_resources"),
]


def evaluate_install_steps(install_status: dict) -> tuple:
    """Pure: evaluate the 7 installation steps from a status dict.

    Distinguishes three states per step (finding 19): True (done),
    False (definitively missing), None (could not be determined - e.g.
    the single-node status probe returned early). Unknown steps are
    NOT reported as missing; the old code counted them as missing and
    claimed 'Installation incomplete (0/7) ... Missing: subscription,
    repos, packages, ...' while -i showed everything OK.

    THE single evaluation for the terminal summary and the PDF report
    (review round 2, M4): the PDF inlined a naive truthiness count and
    treated every undetermined step as incomplete, contradicting the
    terminal above the very same run (C29).

    Returns (steps_done, missing_steps, unknown_count).
    """
    steps_done = 0
    missing_steps = []
    unknown_count = 0
    for label, key in INSTALL_STEP_KEYS:
        value = install_status.get(key)
        if value:
            steps_done += 1
        elif value is False:
            if key == "stonith_configured" and install_status.get("stonith_disabled"):
                missing_steps.append("stonith (device disabled!)")
            else:
                missing_steps.append(label)
        else:
            unknown_count += 1
    return steps_done, missing_steps, unknown_count
