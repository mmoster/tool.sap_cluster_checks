"""PDF section renderers (extracted from report_generator.py).

One _render_* function per report section (executive summary, cluster
configuration, HANA status, check results, recommendations, ...) plus
the output-parsing helpers they share. Each takes the HealthCheckPDF
instance and the data to draw; theme decisions live in report.theme.
"""

from __future__ import annotations

import re

from ..lib.installation import get_redhat_doc_urls
from .theme import FONT_MONO, FONT_SANS, PdfColors


def parse_pcmk_host_map(host_map):
    """Parse a pcs pcmk_host_map value into (node, target) pairs.

    Tolerates the shapes seen in captured pcs output: surrounding double
    or single quotes, embedded spaces, empty segments, and entries
    without a colon (skipped). Pairs are separated by semicolons
    (fence_sbd style) or whitespace (fence_xvm style). Only the first
    colon splits a pair - targets may themselves contain colons (IPv6,
    URIs).
    """
    if not host_map:
        return []
    value = host_map.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    pairs = []
    for entry in re.split(r"[;\s]+", value):
        entry = entry.strip()
        if entry and ":" in entry:
            node, target = entry.split(":", 1)
            pairs.append((node.strip(), target.strip()))
    return pairs


def format_resource_state(resource_state) -> str:
    """Resource state words for the report body (T5, review round 2).

    THE single formatter replacing the inline replace('_',' ') calls:
    underscores become spaces ('partially_running' ->
    'partially running'); an undetermined state renders the honest
    'unknown' placeholder instead of 'None' in the PDF.
    """
    if not resource_state:
        return "unknown"
    return str(resource_state).replace("_", " ")


def is_valid_ip(value: str) -> bool:
    """Check if a string is a valid IPv4 or IPv6 address.

    Delegates to the stdlib ipaddress module (review round 2, C33):
    the old hand-rolled IPv6 regex accepted only fully-expanded
    addresses plus ::1/:: and rejected every legal compressed form
    (2001:db8::1, fe80::1, ...), so real cluster addresses were
    dropped from the report as 'invalid'. The stdlib also accepts
    zone-suffixed IPv6 scope addresses (fe80::1%eth0) that knet/corosync
    configurations carry - displayed as valid is correct for a report.

    The all-digits guard exists because ipaddress.ip_address("10")
    parses as 0.0.0.10 - a hostname fragment like a node number must
    not validate as an IP.
    """
    if not value or not isinstance(value, str) or value.isdigit():
        return False
    import ipaddress

    try:
        ipaddress.ip_address(value.strip())
        return True
    except ValueError:
        return False


def analysis_date_label(cluster_info: dict, now=None, fmt: str = "%d %B %Y, %H:%M") -> str:
    """The report's date row: the ANALYSIS timestamp, not the render date.

    (review round 2, C27): re-rendering a saved analysis YAML (the
    --report offline-transfer path) used to stamp datetime.now() into
    the 'Report Date' row, so an October analysis re-rendered in
    December looked like it was analyzed in December. The analysis
    timestamp travels in cluster_info['timestamp'] (written once at
    analysis time); legacy YAMLs without it fall back to now, and a
    garbage timestamp falls back instead of crashing the render.
    fmt allows the width-constrained page header to use the compact
    form (C27 follow-up: the header showed the RENDER date).
    """
    from datetime import datetime as _dt

    now = now or _dt.now
    raw = cluster_info.get("timestamp")
    if raw:
        try:
            return _dt.fromisoformat(str(raw)).strftime(fmt)
        except (ValueError, TypeError):
            # S-9: a garbage timestamp silently became the render date -
            # the fallback stays, but the value is named
            import logging as _logging

            _logging.getLogger(__name__).debug(
                "report: implausible analysis timestamp %r - falling back to now", raw
            )
    return now().strftime(fmt)


def install_completion(install_status: dict) -> tuple:
    """Install-step completion for the report - via the SAME three-state
    evaluation as the terminal (review round 2, C29/M4): undetermined
    steps are unknown, not missing, and completeness matches the
    terminal ('all 7 done, nothing undetermined').

    Returns (complete, steps_done, missing_steps, unknown_count).
    """
    from ..lib.install_checks import INSTALL_STEP_KEYS, evaluate_install_steps

    steps_done, missing_steps, unknown_count = evaluate_install_steps(install_status or {})
    complete = steps_done >= len(INSTALL_STEP_KEYS) and not unknown_count
    return complete, steps_done, missing_steps, unknown_count


def _sr_topology_of(cluster_info: dict) -> tuple:
    """(topology, from_cib): the database's SR topology (hdbnsutil /
    global.ini) when present, else the CIB-attribute fallback stored in
    replication_status.cib_topology (cluster view, may lag the
    database - callers label it)."""
    db = (cluster_info or {}).get("hana_db_status") or {}
    if db.get("sr_topology"):
        return db["sr_topology"], False
    cib = (db.get("replication_status") or {}).get("cib_topology")
    if cib:
        return cib, True
    return {}, False


def node_role_label(node_hostname: str, cluster_info: dict) -> str:
    """SR-role suffix for a node heading, derived from sr_topology.

    (review round 2, C32): the old headings hardcoded 'Node 1 (Primary
    Site)' / 'Node 2 (Secondary Site)' from DISCOVERY ORDER - the labels
    claimed replication roles nobody had checked. The role lives in
    hana_db_status.sr_topology.sites (per-site role + member hosts);
    a node absent from the topology, an 'unknown' role, or a missing
    topology yields NO suffix - no false claim, ever.
    """
    sites = (_sr_topology_of(cluster_info)[0] or {}).get("sites") or []
    for site in sites:
        if node_hostname in (site.get("hosts") or []):
            role = str(site.get("role") or "").lower()
            if role in ("primary", "secondary"):
                return "(Primary Site)" if role == "primary" else "(Secondary Site)"
            return ""
    return ""


def _strip_pkg_prefix(version_str):
    """Strip the package name prefix from an RPM version string.

    RPM versions follow the pattern 'name-version-release.dist'.
    Since the package name is shown in the row label, we only need
    the version-release part in the table cells.

    Examples:
        corosync-3.1.5-2.el8        -> 3.1.5-2.el8
        pacemaker-2.1.5-9.el8_9.3   -> 2.1.5-9.el8_9.3
        sap-hana-ha-1.0.2-3.el9     -> 1.0.2-3.el9
        not installed                -> not installed
    """
    if not version_str or version_str in ("not installed", "N/A"):
        return version_str
    # Match: everything up to the first hyphen followed by a digit
    m = re.match(r"^[a-zA-Z][a-zA-Z0-9_-]*?-(\d.*)$", version_str)
    if m:
        return m.group(1)
    return version_str


def _render_version_table(pdf, check):
    """Render a version comparison table for CHK_PACKAGE_CONSISTENCY results.

    Shows a table with package names as rows and nodes as columns,
    displaying version differences side-by-side for easy comparison.
    Only renders when the check has a version_table in its details.
    """
    if check.get("check_id") != "CHK_PACKAGE_CONSISTENCY":
        return
    details = check.get("details", {})
    version_table = details.get("version_table")
    if not version_table:
        return

    # Collect all nodes from the version_table values
    all_nodes = []
    for pkg_versions in version_table.values():
        for node in pkg_versions:
            if node not in all_nodes:
                all_nodes.append(node)

    if not all_nodes:
        return

    # Friendly display names for package keys
    pkg_display_names = {
        "pacemaker_version": "pacemaker",
        "corosync_version": "corosync",
        "sap_hana_ha_version": "sap-hana-ha",
        "resource_agents_sap_hana": "resource-agents-sap-hana",
        "resource_agents_sap_hana_scaleout": "res-agents-sap-hana-scaleout",
        "saphanasr_version": "SAPHanaSR",
    }

    # Adapt layout for node count
    num_nodes = len(all_nodes)
    pkg_col_width = 52
    remaining = 186 - pkg_col_width  # 186 = usable width (14mm left margin)
    node_col_width = remaining / num_nodes
    # Use smaller font when many nodes make columns tight
    version_font_size = 7 if node_col_width >= 28 else 6

    # Check if we need a page break (estimate table height)
    row_height = 5
    table_height = (len(version_table) + 1) * row_height + 8
    if pdf.get_y() + table_height > 270:
        pdf.add_page()

    pdf.ln(2)
    pdf.set_x(14)

    # Table header
    pdf.set_fill_color(240, 240, 240)
    pdf.set_font(FONT_SANS, "B", 7)
    pdf.set_text_color(*PdfColors.BLACK)
    pdf.cell(pkg_col_width, row_height, "Package", border=1, fill=True)
    for node in all_nodes:
        display_node = node[:12] if len(node) > 12 else node
        pdf.cell(node_col_width, row_height, display_node, border=1, fill=True, align="C")
    pdf.ln()

    # Table rows - show version-release only (strip package name prefix)
    for pkg_key, node_versions in version_table.items():
        pdf.set_x(14)
        display_name = pkg_display_names.get(pkg_key, pkg_key)
        pdf.set_font(FONT_SANS, "B", 7)
        pdf.set_text_color(*PdfColors.BLACK)
        pdf.cell(pkg_col_width, row_height, display_name, border=1)

        # Determine if values differ (to highlight)
        values = list(node_versions.values())
        has_diff = len(set(str(v) for v in values)) > 1

        ref_value = node_versions.get(all_nodes[0], "N/A")
        pdf.set_font(FONT_MONO, "", version_font_size)
        for node in all_nodes:
            version = node_versions.get(node, "N/A")
            version_str = str(version) if version else "not installed"
            # Strip package name prefix - row label already shows it
            version_str = _strip_pkg_prefix(version_str)
            # Highlight cells that differ from the reference node
            if has_diff and str(version) != str(ref_value):
                pdf.set_text_color(*PdfColors.RED)
            else:
                pdf.set_text_color(*PdfColors.BLACK)
            pdf.cell(node_col_width, row_height, version_str, border=1, align="C")
        pdf.ln()

    pdf.set_text_color(*PdfColors.BLACK)
    pdf.ln(2)


def _render_executive_summary(pdf, summary, cluster_info, install_status, cluster_name, nodes):
    """Render the executive summary section of the PDF report."""
    pdf.chapter_title("Executive Summary")

    total = summary.get("total", 0)
    passed = summary.get("passed", 0)
    failed = summary.get("failed", 0)
    warnings = summary.get("warning_count", 0)
    critical = summary.get("critical_count", 0)

    # Check installation completeness - SAME three-state evaluation as
    # the terminal (review round 2, C29/M4): the inlined naive count
    # treated undetermined steps as incomplete while the terminal
    # explained them as 'could not be determined'
    install_probed = bool(install_status)
    if install_status:
        install_complete, _steps_done, _missing, _unknown = install_completion(install_status)
    else:
        install_complete = True

    # Determine overall status considering both checks and installation
    hana_resource_state = cluster_info.get("hana_resource_state")
    resources_not_managed = hana_resource_state in (
        "stopped",
        "disabled",
        "unmanaged",
        "maintenance",
    )

    # F18 (external audit 2026-12-16): when the installation was never
    # probed (install_status is None), claiming 'installation complete'
    # is false - the wording stays neutral instead.
    status_descriptions = {
        "CRITICAL - INCOMPLETE": "Critical issues found and installation incomplete",
        "FAILED - INCOMPLETE": "Failed checks and installation incomplete",
        "CRITICAL": "Critical issues found, installation complete"
        if install_probed
        else "Critical issues found",
        "NEEDS ATTENTION": "Failed checks found, installation complete"
        if install_probed
        else "Failed checks found",
        "WARNING": "Warnings only, no critical issues",
        "HEALTHY": "All checks passed, cluster fully configured",
    }

    if critical > 0 and not install_complete:
        overall_status = "CRITICAL - INCOMPLETE"
    elif critical > 0:
        overall_status = "CRITICAL"
    elif failed > 0 and not install_complete:
        overall_status = "FAILED - INCOMPLETE"
    elif failed > 0:
        overall_status = "NEEDS ATTENTION"
    elif resources_not_managed:
        overall_status = "WARNING"
        status_descriptions["WARNING"] = (
            f"HANA resource is {hana_resource_state} - not managed by Pacemaker"
        )
    elif warnings > 0:
        overall_status = "WARNING"
    else:
        overall_status = "HEALTHY"

    pdf.set_font(FONT_SANS, "B", 12)
    pdf.cell(40, 8, "Overall Status: ")
    pdf.status_badge(overall_status)
    pdf.ln(6)
    pdf.set_font(FONT_SANS, "I", 9)
    pdf.set_text_color(*PdfColors.GRAY)
    pdf.cell(
        0,
        5,
        status_descriptions.get(overall_status, ""),
        new_x="LMARGIN",
        new_y="NEXT",
    )
    pdf.set_text_color(*PdfColors.BLACK)
    pdf.ln(4)

    info_data = {
        "Cluster Name": cluster_name,
        "Nodes": ", ".join(nodes) if nodes else "N/A",
        "RHEL Version": cluster_info.get("rhel_version", "N/A"),
        "Resource Agent": cluster_info.get("resource_agent", "N/A"),
        "Data Source": cluster_info.get("data_source", "Unknown"),
        "Analysis Date": analysis_date_label(cluster_info),
        "Total Checks": str(total),
        "Passed": str(passed),
        "Failed": str(failed),
        "Critical Issues": str(critical),
        "Warnings": str(warnings),
    }

    pdf.info_table(info_data)
    pdf.ln(5)


def _render_data_source_info(pdf, cluster_info):
    """Render the data source info box for SOSreport analysis."""
    access_method = cluster_info.get("access_method", "unknown")
    if access_method != "sosreport":
        return

    used_cib_xml = cluster_info.get("used_cib_xml", False)
    cluster_running = cluster_info.get("cluster_running", True)

    if used_cib_xml and not cluster_running:
        pdf.set_fill_color(255, 243, 205)
        pdf.set_draw_color(255, 193, 7)
        pdf.set_text_color(133, 100, 4)
        box_title = "INFO: Analyzing SOSreport (cluster was stopped)"
        box_text = (
            "This analysis is based on SOSreport data. The cluster was not running when "
            "the SOSreport was collected, so cluster configuration was read from cib.xml. "
            "Some checks (node status, quorum, resource status) reflect the offline state."
        )
    else:
        pdf.set_fill_color(217, 237, 247)
        pdf.set_draw_color(49, 112, 143)
        pdf.set_text_color(31, 78, 121)
        box_title = "INFO: Analyzing SOSreport (offline data)"
        box_text = (
            "This analysis is based on SOSreport data collected from cluster nodes. "
            "No live SSH access was used. Results reflect the cluster state at the time "
            "the SOSreport was collected."
        )

    pdf.set_line_width(0.5)
    pdf.set_font(FONT_SANS, "B", 11)

    y_start = pdf.get_y()
    pdf.rect(10, y_start, 190, 24, "DF")
    pdf.set_xy(15, y_start + 3)
    pdf.cell(0, 6, box_title, new_x="LMARGIN", new_y="NEXT")

    pdf.set_xy(15, y_start + 10)
    pdf.set_font(FONT_SANS, "", 9)
    pdf.multi_cell(180, 4, box_text)

    pdf.set_text_color(*PdfColors.BLACK)
    pdf.set_line_width(0.2)
    pdf.ln(8)


def _determine_cluster_running(cluster_info, install_status):
    """Determine if the cluster is running, considering install_status for live systems."""
    cluster_running = cluster_info.get("cluster_running", True)
    access_method = cluster_info.get("access_method", "unknown")

    if install_status and access_method != "sosreport":
        has_config = install_status.get("corosync_conf_exists") or install_status.get("cib_exists")
        pacemaker_running = install_status.get("pacemaker_running")
        if has_config and not pacemaker_running:
            cluster_running = False

    return cluster_running


def _render_cluster_not_running_warning(pdf, cluster_info, cluster_running):
    """Render the cluster-not-running warning box."""
    if cluster_running:
        return

    access_method = cluster_info.get("access_method", "unknown")
    if access_method == "sosreport":
        warning_title = "WARNING: Cluster Was Not Running When SOSreport Was Captured"
        warning_text = (
            "The SOSreport was collected while Pacemaker was not running. Health check results "
            "may be incomplete or inaccurate. Checks that require live cluster data (quorum, "
            "node status, resource status, replication status) will report ERROR status. "
            "Consider creating new SOSreports with the cluster running."
        )
    else:
        warning_title = "WARNING: Cluster Services Not Running"
        warning_text = (
            "The cluster is configured but Pacemaker is not running. Health check results "
            "may be incomplete or inaccurate. Checks that require live cluster data (quorum, "
            "node status, resource status, replication status) will report ERROR status."
        )

    pdf.set_fill_color(255, 243, 205)
    pdf.set_draw_color(255, 193, 7)
    pdf.set_line_width(0.5)
    pdf.set_font(FONT_SANS, "B", 11)
    pdf.set_text_color(133, 100, 4)

    y_start = pdf.get_y()
    pdf.rect(10, y_start, 190, 38, "DF")
    pdf.set_xy(15, y_start + 3)
    pdf.cell(0, 6, warning_title, new_x="LMARGIN", new_y="NEXT")

    pdf.set_xy(15, y_start + 10)
    pdf.set_font(FONT_SANS, "", 9)
    pdf.multi_cell(180, 4, warning_text)
    pdf.set_xy(15, y_start + 22)
    pdf.set_font(FONT_SANS, "B", 9)
    pdf.cell(0, 4, "To start the cluster and rerun the health check:")
    pdf.set_xy(15, y_start + 28)
    pdf.set_font(FONT_MONO, "", 9)
    pdf.set_fill_color(245, 245, 245)
    pdf.cell(180, 5, "  pcs cluster start --all", fill=True)

    pdf.set_text_color(*PdfColors.BLACK)
    pdf.set_line_width(0.2)
    pdf.ln(20)


def _render_hana_not_managed_warning(pdf, cluster_info):
    """Render the HANA-resource-not-managed warning box."""
    hana_resource_state = cluster_info.get("hana_resource_state")
    if not hana_resource_state or hana_resource_state not in (
        "stopped",
        "disabled",
        "unmanaged",
        "maintenance",
    ):
        return

    state_descriptions = {
        "stopped": "HANA resource is stopped in Pacemaker",
        "disabled": "HANA resource is disabled in Pacemaker (target-role=Stopped)",
        "unmanaged": "HANA resource is in unmanaged state",
        "maintenance": "HANA resource is in maintenance mode",
    }

    warning_title = f"WARNING: {state_descriptions.get(hana_resource_state)}"
    warning_text = (
        f"The SAP HANA cluster resource is {hana_resource_state}. "
        "HANA is NOT managed by Pacemaker in this state. "
        "Checks that depend on Pacemaker resource status (promoted/unpromoted roles, site roles, "
        "SR status via Pacemaker) have been skipped. "
    )

    hana_db_status_info = cluster_info.get("hana_db_status") or {}
    db_running = hana_db_status_info.get("db_running", False)

    if db_running:
        running_on = hana_db_status_info.get("running_nodes", [])
        warning_text += (
            f"The HANA database is still running ({', '.join(running_on)}). "
            "Replication info was gathered directly from HANA. "
        )
    else:
        warning_text += "The HANA database is NOT running. "

    if hana_resource_state == "disabled":
        warning_text += "To re-enable: pcs resource enable <resource_name>"
    elif hana_resource_state == "stopped":
        warning_text += "To start the resource: pcs resource start <resource_name>"
    elif hana_resource_state == "unmanaged":
        warning_text += "To restore management: pcs resource manage <resource_name>"
    elif hana_resource_state == "maintenance":
        warning_text += "To exit maintenance: pcs resource meta <resource_name> maintenance=false"

    pdf.set_fill_color(255, 243, 205)
    pdf.set_draw_color(255, 193, 7)
    pdf.set_line_width(0.5)
    pdf.set_font(FONT_SANS, "B", 11)
    pdf.set_text_color(133, 100, 4)

    y_start = pdf.get_y()
    box_height = 36 if hana_resource_state == "disabled" else 30
    pdf.rect(10, y_start, 190, box_height, "DF")
    pdf.set_xy(15, y_start + 3)
    pdf.cell(0, 5, warning_title, new_x="LMARGIN", new_y="NEXT")
    pdf.set_xy(15, y_start + 10)
    pdf.set_font(FONT_SANS, "", 9)
    pdf.multi_cell(180, 4, warning_text)

    pdf.set_text_color(*PdfColors.BLACK)
    pdf.set_line_width(0.2)
    pdf.ln(8)


def _render_cluster_configuration(pdf, cluster_info, nodes, verbose):
    """Render the cluster configuration section of the PDF report."""
    pdf.chapter_title("Cluster Configuration")

    pdf.info_table(
        {
            "HANA Landscape": cluster_info.get("cluster_type", "Scale-Up"),
            "Node Count": str(len(nodes)),
            "Pacemaker": cluster_info.get("pacemaker_version", "N/A"),
        }
    )

    pdf.ln(5)

    # Node list
    pdf.sub_section("Cluster Nodes")
    is_scale_out = cluster_info.get("cluster_type") == "Scale-Out"
    majority_makers = cluster_info.get("majority_makers", []) if is_scale_out else []
    resource_config = cluster_info.get("resource_config") or {}
    hana_excluded_node = resource_config.get("hana_excluded_node")
    excluded_nodes = set(majority_makers)
    if hana_excluded_node:
        excluded_nodes.add(hana_excluded_node)

    def _hardware_suffix(node):
        """Per-node facts: primary IP, CPU count, RAM (when collected)."""
        hardware = (cluster_info.get("node_hardware") or {}).get(node)
        if not hardware:
            return ""
        parts = []
        if hardware.get("ip"):
            parts.append(f"IP {hardware['ip']}")
        if hardware.get("cpus") is not None:
            parts.append(f"{hardware['cpus']} CPUs")
        if hardware.get("ram_gib") is not None:
            parts.append(f"{hardware['ram_gib']} GiB RAM")
        return f" ({', '.join(parts)})" if parts else ""

    for node in nodes:
        pdf.set_font(FONT_SANS, "", 10)
        pdf.cell(5, 6, "-")
        if node in majority_makers:
            pdf.set_font(FONT_SANS, "I", 10)
            pdf.cell(
                0,
                6,
                f"{node} (MajorityMaker){_hardware_suffix(node)}",
                new_x="LMARGIN",
                new_y="NEXT",
            )
        elif node in excluded_nodes:
            pdf.set_font(FONT_SANS, "I", 10)
            pdf.cell(
                0,
                6,
                f"{node} (no HANA resources - excluded by constraints){_hardware_suffix(node)}",
                new_x="LMARGIN",
                new_y="NEXT",
            )
        else:
            pdf.cell(
                0,
                6,
                f"{node}{_hardware_suffix(node)}",
                new_x="LMARGIN",
                new_y="NEXT",
            )

    if excluded_nodes:
        pdf.ln(2)
        pdf.set_font(FONT_SANS, "I", 8)
        pdf.set_text_color(100, 100, 100)
        if majority_makers:
            pdf.multi_cell(
                0,
                4,
                "Note: MajorityMaker node(s) have location constraints with resource-discovery=never "
                "to prevent SAPHanaTopology and SAPHanaController from running on these nodes.",
            )
        else:
            non_mm_excluded = excluded_nodes - set(majority_makers)
            if non_mm_excluded:
                pdf.multi_cell(
                    0,
                    4,
                    f"Note: {', '.join(sorted(non_mm_excluded))} excluded from SAPHana resources by "
                    f"location constraints (resource-discovery=never).",
                )
        pdf.set_text_color(*PdfColors.BLACK)

    pdf.ln(5)

    _render_node_details(pdf, cluster_info, verbose)
    _render_hana_parameters(pdf, cluster_info, nodes, excluded_nodes, verbose)


def _render_node_details(pdf, cluster_info, verbose):
    """Node 1/2 tables with the sr_topology role suffix (C32). Verbatim
    from _render_cluster_configuration (M2, five-pillar review)."""
    # Node Details
    node1_hostname = cluster_info.get("node1_hostname", "")
    node1_fqdn = cluster_info.get("node1_fqdn", "")
    node1_ip = cluster_info.get("node1_ip", "")
    node2_hostname = cluster_info.get("node2_hostname", "")
    node2_fqdn = cluster_info.get("node2_fqdn", "")
    node2_ip = cluster_info.get("node2_ip", "")

    node1_ip_valid = node1_ip if is_valid_ip(node1_ip) else ""
    node2_ip_valid = node2_ip if is_valid_ip(node2_ip) else ""

    if verbose or node1_hostname or node1_ip_valid:
        if node1_hostname or node1_fqdn or node1_ip_valid:
            # Role suffix from sr_topology, never from discovery order
            # (review round 2, C32) - no false role claims
            pdf.sub_section(f"Node 1 {node_role_label(node1_hostname, cluster_info)}".strip())
            node1_info = {}
            if node1_hostname:
                node1_info["Hostname"] = node1_hostname
            if node1_fqdn:
                node1_info["FQDN"] = node1_fqdn
            if node1_ip_valid:
                node1_info["IP Address"] = node1_ip_valid
            if node1_info:
                pdf.info_table(node1_info)
            pdf.ln(3)

        if node2_hostname or node2_fqdn or node2_ip_valid:
            pdf.sub_section(f"Node 2 {node_role_label(node2_hostname, cluster_info)}".strip())
            node2_info = {}
            if node2_hostname:
                node2_info["Hostname"] = node2_hostname
            if node2_fqdn:
                node2_info["FQDN"] = node2_fqdn
            if node2_ip_valid:
                node2_info["IP Address"] = node2_ip_valid
            if node2_info:
                pdf.info_table(node2_info)
            pdf.ln(3)


def _render_hana_parameters(pdf, cluster_info, nodes, excluded_nodes, verbose):
    """SAP HANA configuration, HA parameters, the SAPHanaTopology/
    Controller resources, VIP resources and the STONITH section (with
    the pcmk_host_map table). Verbatim from
    _render_cluster_configuration."""
    # SAP HANA HA Parameters
    sid = cluster_info.get("sid")
    show_hana_config = sid or verbose
    if show_hana_config:
        pdf.sub_section("SAP HANA Configuration")
        hana_config = {}
        if sid:
            hana_config["SID"] = sid
        if cluster_info.get("instance_number"):
            hana_config["Instance Number"] = cluster_info.get("instance_number")
        if cluster_info.get("virtual_ip"):
            hana_config["Virtual IP (Primary)"] = cluster_info.get("virtual_ip")
        if cluster_info.get("secondary_vip"):
            hana_config["Virtual IP (Secondary)"] = cluster_info.get("secondary_vip")
        if cluster_info.get("replication_mode"):
            hana_config["Replication Mode"] = cluster_info.get("replication_mode")
        if cluster_info.get("operation_mode"):
            hana_config["Operation Mode"] = cluster_info.get("operation_mode")
        if cluster_info.get("secondary_read") is not None:
            hana_config["Secondary Read Enabled"] = str(cluster_info.get("secondary_read"))
        site1 = cluster_info.get("site1_name", "")
        site2 = cluster_info.get("site2_name", "")
        sites = cluster_info.get("sites", [])
        if isinstance(sites, dict):
            sites = list(sites.values()) if sites else []
        if site1:
            hana_config["Site 1 Name"] = site1
        if site2:
            hana_config["Site 2 Name"] = site2
        elif sites and not site1:
            hana_config["Sites"] = ", ".join(str(s) for s in sites)
        if hana_config:
            pdf.info_table(hana_config)
        pdf.ln(3)

        # HA Parameters
        ha_config = {}
        if cluster_info.get("prefer_site_takeover") is not None:
            ha_config["Prefer Site Takeover"] = str(cluster_info.get("prefer_site_takeover"))
        if cluster_info.get("automated_register") is not None:
            ha_config["Automated Register"] = str(cluster_info.get("automated_register"))
        if cluster_info.get("duplicate_primary_timeout") is not None:
            ha_config["Duplicate Primary Timeout"] = str(
                cluster_info.get("duplicate_primary_timeout")
            )
        if cluster_info.get("migration_threshold") is not None:
            ha_config["Migration Threshold"] = str(cluster_info.get("migration_threshold"))
        if ha_config:
            pdf.sub_section("HA Parameters")
            pdf.info_table(ha_config)
        pdf.ln(3)
        # SAPHanaTopology Resource
        topology_resource = cluster_info.get("topology_resource")
        if topology_resource:
            pdf.sub_section("SAPHanaTopology Resource")
            hana_nodes = [n for n in nodes if n not in excluded_nodes]
            clone_desc = f"clone (runs on: {', '.join(hana_nodes)})"
            topo_config = {
                "Resource Name": topology_resource,
                "Resource Agent": "SAPHanaTopology",
                "Clone Type": clone_desc,
                "interleave": "true",
            }
            if excluded_nodes:
                topo_config["Excluded Nodes"] = (
                    ", ".join(sorted(excluded_nodes)) + " (resource-discovery=never)"
                )
            pdf.info_table(topo_config)
            pdf.ln(3)

        # SAPHanaController / SAPHana Resource
        res_config = {}
        resource_type = cluster_info.get("resource_type")
        resource_name = cluster_info.get("resource_name")
        if resource_type and resource_name:
            if resource_type == "SAPHanaController":
                pdf.sub_section("SAPHanaController Resource")
                res_config["Resource Name"] = resource_name
                res_config["Resource Agent"] = "SAPHanaController"
                res_config["Clone Type"] = "promotable (promoted/unpromoted)"
                res_config["interleave"] = "true"
                if excluded_nodes:
                    res_config["Excluded Nodes"] = (
                        ", ".join(sorted(excluded_nodes)) + " (resource-discovery=never)"
                    )
            else:
                pdf.sub_section("SAPHana Resource")
                res_config["Resource Name"] = resource_name
                res_config["Resource Agent"] = "SAPHana"
                res_config["Clone Type"] = "promotable (promoted/unpromoted)"
            pdf.info_table(res_config)
            pdf.ln(3)

        # VIP Resources
        vip_config = {}
        if cluster_info.get("vip_resource"):
            vip_config["Primary VIP Resource"] = cluster_info.get("vip_resource")
        if cluster_info.get("secondary_vip_resource"):
            vip_config["Secondary VIP Resource"] = cluster_info.get("secondary_vip_resource")
        if vip_config:
            pdf.sub_section("Virtual IP Resources")
            pdf.info_table(vip_config)
        pdf.ln(3)

        # STONITH Configuration
        stonith_config = {}
        if cluster_info.get("stonith_device"):
            stonith_config["STONITH Device"] = cluster_info.get("stonith_device")
        stonith_params = cluster_info.get("stonith_params")
        if stonith_params:
            if stonith_params.get("ssl"):
                stonith_config["SSL Enabled"] = "Yes" if stonith_params.get("ssl") == "1" else "No"
            if stonith_params.get("ssl_insecure"):
                stonith_config["SSL Insecure"] = (
                    "Yes" if stonith_params.get("ssl_insecure") == "1" else "No"
                )
        if stonith_config:
            pdf.sub_section("STONITH/Fencing Configuration")
            pdf.info_table(stonith_config)
            if stonith_params and stonith_params.get("pcmk_host_map"):
                pdf.ln(3)
                pdf.set_font(FONT_SANS, "B", 9)
                pdf.cell(
                    0,
                    5,
                    "STONITH Host Mapping (pcmk_host_map):",
                    new_x="LMARGIN",
                    new_y="NEXT",
                )
                pdf.ln(1)
                pdf.set_fill_color(240, 240, 240)
                pdf.set_font(FONT_SANS, "B", 8)
                pdf.cell(60, 5, "Cluster Node", border=1, fill=True)
                pdf.cell(
                    80,
                    5,
                    "STONITH Target",
                    border=1,
                    fill=True,
                    new_x="LMARGIN",
                    new_y="NEXT",
                )
                pdf.set_font(FONT_SANS, "", 8)
                for node, target in parse_pcmk_host_map(stonith_params.get("pcmk_host_map", "")):
                    pdf.cell(60, 5, node, border=1)
                    pdf.cell(80, 5, target, border=1, new_x="LMARGIN", new_y="NEXT")
    pdf.ln(5)


def _render_hana_db_status(pdf, cluster_info):
    """Render the HANA database status and replication section."""
    hana_db_status = cluster_info.get("hana_db_status")
    if not hana_db_status:
        pdf.ln(5)
        return

    pdf.sub_section("HANA Database Status")

    # Keys the DB probe never wrote (sosreport analysis, probe failure)
    # are 'not determinable' - the old defaults claimed 'Database
    # Running: No' / 'Managed: No' for data nobody had checked
    db_running = hana_db_status.get("db_running")
    hana_managed = hana_db_status.get("hana_managed")
    running_nodes = hana_db_status.get("running_nodes", [])
    stopped_nodes = hana_db_status.get("stopped_nodes", [])
    resource_state = hana_db_status.get("hana_resource_state", "unknown")

    db_status_info = {}
    hana_version = hana_db_status.get("hana_version")
    if hana_version:
        hana_sp = hana_db_status.get("hana_sp", "")
        version_display = hana_version
        if hana_sp:
            version_display += f" (SPS{hana_sp})"
        db_status_info["HANA Version"] = version_display
    if db_running is None:
        db_status_info["Database Running"] = NOT_DETERMINABLE
    elif db_running:
        db_status_info["Database Running"] = f"Yes ({', '.join(running_nodes)})"
    else:
        db_status_info["Database Running"] = "No"
    if stopped_nodes:
        db_status_info["Database Stopped On"] = ", ".join(stopped_nodes)

    if hana_managed is None:
        db_status_info["Managed by Cluster"] = NOT_DETERMINABLE
    elif hana_managed:
        db_status_info["Managed by Cluster"] = f"Yes (resource {resource_state})"
    else:
        reason = (
            f"resource {resource_state}" if resource_state != "unknown" else "cluster not running"
        )
        db_status_info["Managed by Cluster"] = f"No ({reason})"

    db_status_info["Resource State"] = format_resource_state(resource_state)

    pdf.info_table(db_status_info)
    pdf.ln(3)

    _render_system_replication(pdf, cluster_info, hana_db_status, hana_managed)
    pdf.ln(5)


NOT_DETERMINABLE = "not determinable"


def replication_overview(cluster_info: dict) -> dict:
    """Pure: the System Replication facts from a report YAML dict.

    ONE derivation for the PDF section and --show-config: overall
    status (verified by CHK_HANA_SR_DETAIL on the primary), topology
    mapping, the configured replication/operation mode, the data
    source, and per-site rows. Every value no source determined is
    NOT_DETERMINABLE - sosreports may lack the HANA data, and the
    report must say so instead of hiding the line or guessing.
    """
    db = cluster_info.get("hana_db_status") or {}
    status = db.get("replication_status") or {}
    topology, topology_from_cib = _sr_topology_of(cluster_info)
    overall = status.get("overall_status")
    source = db.get("sr_source")
    if topology_from_cib:
        source = source or status.get("cib_source")
    if overall and status.get("status_node"):
        overall = f"{overall} (primary {status['status_node']})"
    elif not overall and status.get("cib_status"):
        # the database did not answer: the HA/DR hook's CIB attribute
        # is the cluster's view and may lag the database - labeled so
        hooks = ", ".join(f"{s}={v}" for s, v in sorted((status.get("cib_sr_hook") or {}).items()))
        overall = (
            f"{status['cib_status']} (cluster view: CIB srHook {hooks} - may lag the database)"
        )
        source = source or status.get("cib_source")
    sites = []
    for site in topology.get("sites") or []:
        role = site.get("role") or ""
        if role == "primary":
            repl = "primary"
        else:
            repl = site.get("replication_mode") or NOT_DETERMINABLE
            if repl == NOT_DETERMINABLE and role == "secondary":
                # the configured mode (global.ini / SR detail check)
                # applies to the secondary site
                configured = cluster_info.get("replication_mode") or status.get("replication_mode")
                if configured:
                    repl = f"{configured} (configured)"
        sites.append(
            {
                "name": site.get("name") or NOT_DETERMINABLE,
                "role": role if role in ("primary", "secondary") else NOT_DETERMINABLE,
                "replication_mode": repl,
                "op_mode": site.get("op_mode") or NOT_DETERMINABLE,
                "hosts": ", ".join(site.get("hosts") or []) or NOT_DETERMINABLE,
            }
        )
    mapping = topology.get("mapping")
    if mapping and topology_from_cib:
        mapping = f"{mapping} (cluster view: CIB attributes)"
    return {
        "overall_status": overall or NOT_DETERMINABLE,
        "mapping": mapping or NOT_DETERMINABLE,
        "replication_mode": cluster_info.get("replication_mode")
        or status.get("replication_mode")
        or NOT_DETERMINABLE,
        "operation_mode": cluster_info.get("operation_mode") or NOT_DETERMINABLE,
        "source": source or NOT_DETERMINABLE,
        "sites": sites,
    }


def _render_system_replication(pdf, cluster_info, hana_db_status, hana_managed):
    """The System Replication block - always rendered for HANA clusters.

    Overall replication status, mapping, configured modes and data
    source as an info table, then the per-site table (Site, Role,
    Replication Mode, Operation Mode, HANA Instances). The old 'Mode'
    column printed the OPERATION mode (logreplay) under a label that
    read as the replication mode (sync); both are explicit now. Values
    nothing determined read 'not determinable'.
    """
    overview = replication_overview(cluster_info)
    pdf.sub_section("System Replication")
    pdf.info_table(
        {
            "Replication Status": overview["overall_status"],
            "Topology": overview["mapping"],
            "Replication Mode": overview["replication_mode"],
            "Operation Mode": overview["operation_mode"],
            "Source": overview["source"],
        }
    )
    pdf.ln(2)

    if overview["sites"]:
        if hana_managed is False:
            pdf.set_font(FONT_SANS, "B", 8)
            pdf.set_text_color(133, 100, 4)
            pdf.cell(
                0,
                4,
                "Note: HANA is NOT managed by Pacemaker",
                new_x="LMARGIN",
                new_y="NEXT",
            )

        pdf.set_text_color(*PdfColors.BLACK)
        pdf.ln(2)

        row_h = 5
        pdf.set_fill_color(240, 240, 240)
        pdf.set_font(FONT_SANS, "B", 8)
        pdf.cell(28, row_h, "Site", border=1, fill=True)
        pdf.cell(28, row_h, "Role", border=1, fill=True)
        pdf.cell(32, row_h, "Replication Mode", border=1, fill=True, align="C")
        pdf.cell(32, row_h, "Operation Mode", border=1, fill=True, align="C")
        pdf.cell(70, row_h, "HANA Instances", border=1, fill=True)
        pdf.ln()

        for site in overview["sites"]:
            pdf.set_font(FONT_SANS, "B", 8)
            pdf.cell(28, row_h, site["name"], border=1)

            role = site["role"]
            if role == "primary":
                pdf.set_text_color(*PdfColors.GREEN)
            elif role == "secondary":
                pdf.set_text_color(0, 100, 180)
            pdf.cell(28, row_h, role, border=1)
            pdf.set_text_color(*PdfColors.BLACK)

            pdf.set_font(FONT_SANS, "", 8)
            pdf.cell(32, row_h, site["replication_mode"], border=1, align="C")
            pdf.cell(32, row_h, site["op_mode"], border=1, align="C")
            pdf.set_font(FONT_MONO, "", 8)
            pdf.cell(70, row_h, site["hosts"], border=1)
            pdf.ln()

        pdf.set_font(FONT_SANS, "", 10)
        pdf.ln(3)
    else:
        # no site data in this capture (sosreport without the HANA
        # SR output, probe failure): say so instead of hiding it
        pdf.set_font(FONT_SANS, "I", 8)
        pdf.set_text_color(100, 100, 100)
        pdf.multi_cell(
            0,
            4,
            "Per-site replication data: not determinable (no hdbnsutil / "
            "global.ini output in the collected data).",
        )
        pdf.set_text_color(*PdfColors.BLACK)
        pdf.set_font(FONT_SANS, "", 10)
        pdf.ln(2)


def _capped_list(pdf, items: list, cap: int, label: str = "items") -> None:
    """Render a mono-font list with an italic overflow notice.

    M2/M1.12 (five-pillar review): this pattern existed five times with
    five hand-synced overflow notices; one helper now. The items are
    printed as-is (mono, indented); '... and N more <label>' follows
    when the list exceeds the cap."""
    for item in items[:cap]:
        pdf.set_x(10)
        pdf.multi_cell(0, 4, item)
    if len(items) > cap:
        overflow = len(items) - cap
        notice = (
            f"  ... and {overflow} more {label}".rstrip() if label else f"  ... and {overflow} more"
        )
        pdf.set_font(FONT_SANS, "I", 8)
        pdf.set_x(10)
        pdf.cell(0, 4, notice, new_x="LMARGIN", new_y="NEXT")


def _render_configured_resources(pdf, cluster_info):
    """Render the configured resources section from cib.xml."""
    resource_config = cluster_info.get("resource_config")
    if not resource_config or not resource_config.get("available"):
        return

    pdf.add_page()
    pdf.chapter_title("Configured Resources (from cib.xml)")

    resources = resource_config.get("resources", {})
    if resources.get("list"):
        pdf.sub_section("Cluster Resources")
        pdf.set_font(FONT_MONO, "", 8)
        _capped_list(pdf, [f"- {r[:90]}" for r in resources.get("list", [])], 20, "resources")
        pdf.ln(3)

    sap_hana = resource_config.get("sap_hana", {})
    if sap_hana:
        pdf.sub_section("SAP HANA Resource Configuration")
        for resource_name, attrs in sap_hana.items():
            pdf.set_font(FONT_SANS, "B", 9)
            pdf.cell(0, 5, resource_name[:60], new_x="LMARGIN", new_y="NEXT")
            pdf.set_font(FONT_MONO, "", 8)
            for key, value in attrs.items():
                val_str = str(value)[:80]
                pdf.cell(0, 4, f"  {key}={val_str}", new_x="LMARGIN", new_y="NEXT")
            pdf.ln(2)

    constraints = resource_config.get("constraints", {})

    resource_discovery = constraints.get("resource_discovery", [])
    if resource_discovery:
        pdf.sub_section("Resource Discovery Settings")
        pdf.set_font(FONT_MONO, "", 8)
        _capped_list(pdf, resource_discovery, 15, label="")
        pdf.ln(3)

    location = constraints.get("location", [])
    if location:
        pdf.sub_section("Location Constraints")
        pdf.set_font(FONT_MONO, "", 7)
        shown = 0
        for loc in location:
            if shown >= 20:
                break
            if loc.startswith("resource") or loc.startswith("Resource"):
                pdf.set_x(10)
                pdf.multi_cell(0, 3.5, loc)
                shown += 1
        if (
            len([ln for ln in location if ln.startswith("resource") or ln.startswith("Resource")])
            > 20
        ):
            pdf.set_font(FONT_SANS, "I", 8)
            pdf.set_x(10)
            pdf.cell(
                0,
                4,
                "  ... more constraints in full output",
                new_x="LMARGIN",
                new_y="NEXT",
            )
        pdf.ln(3)

    colocation = constraints.get("colocation", [])
    if colocation:
        pdf.sub_section("Colocation Constraints")
        pdf.set_font(FONT_MONO, "", 8)
        _capped_list(pdf, colocation, 10)
        pdf.ln(3)

    order = constraints.get("order", [])
    if order:
        pdf.sub_section("Order Constraints")
        pdf.set_font(FONT_MONO, "", 8)
        _capped_list(pdf, order, 10)
        pdf.ln(3)

    stonith = resource_config.get("stonith", {})
    if stonith.get("devices"):
        pdf.sub_section("STONITH Devices (from cib.xml)")
        pdf.set_font(FONT_MONO, "", 8)
        _capped_list(pdf, stonith.get("devices", []), 10)
        pdf.ln(3)

    pdf.ln(5)


def _render_check_results(pdf, results, cluster_running, verbose):
    """Render the health check results section. Returns (failed_checks, warning_checks)."""
    pdf.add_page()
    pdf.chapter_title("Health Check Results")

    # Shared partition (review round 2, C28): what the sections show
    # and what the executive summary counts come from ONE definition -
    # FAILED with WARNING or INFO severity is a warning, and INFO no
    # longer leaks into the Failed list.
    from ..lib.cluster_report import partition_check_findings

    parts = partition_check_findings(results)
    passed_checks = parts["passed"]
    failed_checks = parts["failed"]
    warning_checks = parts["warnings"]
    error_checks = parts["errors"]
    skipped_checks = parts["skipped"]

    if failed_checks or error_checks:
        pdf.sub_section("Failed Checks")

        if error_checks and not cluster_running:
            pdf.set_fill_color(255, 243, 205)
            pdf.set_draw_color(255, 193, 7)
            pdf.set_line_width(0.3)
            y_note = pdf.get_y()
            pdf.rect(10, y_note, 190, 16, "DF")
            pdf.set_xy(15, y_note + 2)
            pdf.set_font(FONT_SANS, "B", 9)
            pdf.set_text_color(133, 100, 4)
            pdf.cell(
                0,
                5,
                "Cluster Not Running - Some checks cannot retrieve live data",
                new_x="LMARGIN",
                new_y="NEXT",
            )
            pdf.set_xy(15, y_note + 8)
            pdf.set_font(FONT_SANS, "", 8)
            pdf.multi_cell(
                180,
                4,
                "ERROR status below may be caused by the stopped cluster. Start the cluster "
                "with 'pcs cluster start --all' and rerun the health check for accurate results.",
            )
            pdf.set_text_color(*PdfColors.BLACK)
            pdf.set_line_width(0.2)
            pdf.ln(5)

        for check in failed_checks + error_checks:
            pdf.check_result_row(
                check.get("check_id", "N/A"),
                check.get("description", ""),
                check.get("status", "FAILED"),
                check.get("message", ""),
                check.get("node", ""),
            )
            _render_version_table(pdf, check)

        if error_checks and cluster_running:
            pdf.ln(3)
            pdf.set_font(FONT_SANS, "I", 9)
            pdf.set_text_color(*PdfColors.GRAY)
            pdf.multi_cell(
                0,
                5,
                "Note: Some checks report ERROR status when data could not be retrieved. "
                "This may indicate a problem with the cluster configuration or services.",
            )
            pdf.set_text_color(0, 0, 0)
            pdf.ln(3)

    if warning_checks:
        pdf.sub_section("Warnings")
        for check in warning_checks:
            pdf.check_result_row(
                check.get("check_id", "N/A"),
                check.get("description", ""),
                "WARNING",
                check.get("message", ""),
                check.get("node", ""),
            )
            _render_version_table(pdf, check)

    if passed_checks:
        pdf.sub_section(f"Passed Checks ({len(passed_checks)})")

        if verbose:
            for check in passed_checks:
                pdf.check_result_row(
                    check.get("check_id", "N/A"),
                    check.get("description", ""),
                    check.get("status", "PASSED"),
                    check.get("message", ""),
                    check.get("node", ""),
                )
                _render_version_table(pdf, check)
        else:
            pdf.set_font(FONT_SANS, "", 9)
            pdf.set_text_color(*PdfColors.GREEN)
            for i, check in enumerate(passed_checks):
                if i > 0 and i % 3 == 0:
                    pdf.ln(5)
                pdf.cell(
                    60,
                    5,
                    f"[OK] {check.get('check_id', 'N/A')}",
                    new_x="LMARGIN" if (i % 3 == 2) else "RIGHT",
                    new_y="NEXT" if (i % 3 == 2) else "TOP",
                )
            pdf.ln(8)

    if skipped_checks:
        pdf.sub_section(f"Skipped Checks ({len(skipped_checks)})")

        if verbose:
            for check in skipped_checks:
                pdf.check_result_row(
                    check.get("check_id", "N/A"),
                    check.get("description", ""),
                    check.get("status", "SKIPPED"),
                    check.get("message", ""),
                    check.get("node", ""),
                )
        else:
            pdf.set_font(FONT_SANS, "I", 9)
            pdf.set_text_color(*PdfColors.GRAY)
            skip_reasons = set()
            for c in skipped_checks:
                msg = c.get("message", "")
                if "not installed" in msg.lower():
                    skip_reasons.add("SAP HANA not installed")
                elif "legacy scale-up" in msg.lower():
                    skip_reasons.add("not applicable (legacy scale-up)")
                elif "majority maker" in msg.lower():
                    skip_reasons.add("not applicable (Majority Maker)")
                elif "scale-out" in msg.lower() or "scale-up" in msg.lower():
                    skip_reasons.add("not applicable (cluster type)")
                else:
                    # M2 nit (five-pillar review): the dead 'not
                    # applicable' elif - its else did the same
                    skip_reasons.add("not applicable")
            reason_text = ", ".join(sorted(skip_reasons)) if skip_reasons else "not applicable"
            pdf.body_text(f"Skipped {len(skipped_checks)} checks ({reason_text})")

    return failed_checks, warning_checks


def _render_recommendations(pdf, failed_checks, warning_checks):
    """Render the recommendations section based on check results.

    The specific boxes below cover known failure patterns of the
    established checks. The generic fallback (architecture review
    2026-12-18, follow-up) renders one box per FAILED check that no
    specific box covered - a check added after this list was written
    (ERS/ASCS checks are next) must never be swallowed by the
    'no critical issues found' closing text, which would contradict
    the Failed Checks section on the previous page.
    """
    pdf.add_page()
    pdf.chapter_title("Recommendations")

    priority = 1
    # check_ids whose failure got a specific box above
    handled = set()

    if any(c.get("check_id") == "CHK_STONITH_CONFIG" for c in failed_checks):
        handled.add("CHK_STONITH_CONFIG")
        pdf.recommendation_box(
            str(priority),
            "Configure STONITH/Fencing",
            "STONITH is required for production SAP HANA clusters to ensure data integrity.",
            [
                (
                    "# Option A: Configure real STONITH (production)\n"
                    "pcs stonith create fence_node1 fence_ipmilan \\\n"
                    "    ipaddr=<IPMI_IP> login=<USER> passwd=<PASS> \\\n"
                    "    lanplus=1 pcmk_host_list=node1"
                ),
                "# Option B: Disable STONITH (test/dev only)\npcs property set stonith-enabled=false",
            ],
        )
        priority += 1

    if any(c.get("check_id") == "CHK_HANA_INSTALLED" for c in failed_checks):
        handled.add("CHK_HANA_INSTALLED")
        pdf.recommendation_box(
            str(priority),
            "Install SAP HANA",
            "SAP HANA database is not installed on one or more cluster nodes.",
            ["# Run SAP HANA installation\n./hdblcm --action=install --sid=<SID> --number=<INST>"],
        )
        priority += 1

    if any(c.get("check_id") in ["CHK_CLONE_CONFIG", "CHK_RESOURCE_STATUS"] for c in failed_checks):
        handled |= {"CHK_CLONE_CONFIG", "CHK_RESOURCE_STATUS"} & {
            c.get("check_id") for c in failed_checks
        }
        pdf.recommendation_box(
            str(priority),
            "Configure SAP HANA Cluster Resources",
            "SAP HANA cluster resources are not configured. Configure SAPHana and SAPHanaTopology resources.",
            [
                (
                    "# Create SAPHanaTopology resource\n"
                    "pcs resource create SAPHanaTopology_<SID>_<INST> SAPHanaTopology \\\n"
                    "    SID=<SID> InstanceNumber=<INST> \\\n"
                    "    clone clone-max=2 clone-node-max=1 interleave=true"
                ),
                (
                    "# Create SAPHana resource\n"
                    "pcs resource create SAPHana_<SID>_<INST> SAPHana \\\n"
                    "    SID=<SID> InstanceNumber=<INST> \\\n"
                    "    PREFER_SITE_TAKEOVER=true DUPLICATE_PRIMARY_TIMEOUT=7200 \\\n"
                    "    promotable notify=true clone-max=2 clone-node-max=1"
                ),
            ],
        )
        priority += 1

    all_failed = failed_checks + warning_checks

    # Detect whether standby nodes are the root cause of downstream failures.
    # CHK_NODE_STATUS warning + CHK_PROMOTED_ROLES/CHK_SITE_ROLES failure
    # together mean "standby caused the missing failover target".
    has_standby = any(
        c.get("check_id") == "CHK_NODE_STATUS" and "standby" in (c.get("message") or "").lower()
        for c in all_failed
    )
    has_no_failover = any(
        c.get("check_id") in ["CHK_PROMOTED_ROLES", "CHK_SITE_ROLES"] for c in all_failed
    )

    if has_no_failover:
        handled |= {"CHK_PROMOTED_ROLES", "CHK_SITE_ROLES"} & {
            c.get("check_id") for c in failed_checks
        }
        if has_standby:
            # Standby is the known root cause - provide targeted guidance
            pdf.recommendation_box(
                str(priority),
                "HA Degraded - Node in Standby",
                "A cluster node is in standby mode, which caused Pacemaker to "
                "remove the HANA secondary/unpromoted instance. Automatic failover "
                "is not possible while the node remains in standby. "
                "This also explains the missing failover target in "
                "CHK_PROMOTED_ROLES / CHK_SITE_ROLES.",
                [
                    "# Diagnose: check node and replication status\n"
                    "pcs status nodes\n"
                    "SAPHanaSR-showAttr",
                    "# Remediate: bring the standby node back online\npcs node unstandby <node>",
                    "# After remediation, re-check:\n# ./sap_cluster_checks.py -D",
                ],
            )
        else:
            # No standby detected - generic guidance
            pdf.recommendation_box(
                str(priority),
                "HA Degraded - No Failover Target",
                "The cluster has no secondary/unpromoted HANA instance. "
                "Automatic failover is not possible. Check if a node is in standby "
                "or if System Replication is broken.",
                [
                    "# Diagnose: check node and replication status\n"
                    "pcs status nodes\n"
                    "SAPHanaSR-showAttr",
                    "# Remediate (if node is in standby):\n# pcs node unstandby <node>",
                    "# After remediation, re-check:\n# ./sap_cluster_checks.py -D",
                ],
            )
        priority += 1

    if any(c.get("check_id") == "CHK_NODE_STATUS" for c in all_failed):
        handled.add("CHK_NODE_STATUS")
        standby_detail = ""
        if has_no_failover:
            standby_detail = (
                " This is the root cause for the degraded HA status "
                "(missing failover target) reported above."
            )
        pdf.recommendation_box(
            str(priority),
            "Cluster Node Offline or in Standby",
            "One or more cluster nodes are not online, reducing cluster "
            "redundancy." + standby_detail,
            [
                "# Diagnose: check node status\npcs status nodes",
                "# Remediate (if node is in standby):\n# pcs node unstandby <node>",
                "# After remediation, re-check:\n# ./sap_cluster_checks.py -D",
            ],
        )
        priority += 1

    if any(
        c.get("check_id") == "CHK_RESOURCE_STATUS" and "still running" in c.get("message", "")
        for c in all_failed
    ):
        handled.add("CHK_RESOURCE_STATUS")
        pdf.recommendation_box(
            str(priority),
            "HANA Running on Standby Node",
            "HANA processes are still running on a node that is in standby. "
            "Pacemaker reports the resource as Stopped, but SAPHanaController "
            "does not stop HANA when a node enters standby. The HANA instance "
            "is running unmanaged outside cluster control.",
            [
                "# Diagnose: check node status and HANA processes\n"
                "pcs status nodes\n"
                "su - <sid>adm -c 'sapcontrol -nr <inst> -function GetProcessList'",
                "# Option 1: Bring node back online\npcs node unstandby <node>",
                "# Option 2: Stop HANA on the standby node\nsu - <sid>adm -c 'HDB stop'",
            ],
        )
        priority += 1

    # Generic fallback (architecture review 2026-12-18, follow-up):
    # every FAILED check that no specific box above covered gets its
    # own box, rendered purely from the analysis YAML - the check's
    # description, message, and remediation hint (written into each
    # result by the report step). A check added after the specific
    # boxes were written (ERS/ASCS checks are next) appears here
    # automatically instead of being contradicted by the closing
    # 'no critical issues found' text.
    for check in failed_checks:
        check_id = check.get("check_id", "N/A")
        if check_id in handled:
            continue
        title = f"Review {check_id}"
        description = check.get("description") or "No description in the rule."
        message = check.get("message") or ""
        body = f"{description}: {message}" if message else description
        steps = []
        remediation = (check.get("remediation") or "").strip()
        if remediation:
            steps.append(remediation)
        steps.append(f"# Check details:\n# sap-hc --describe {check_id}")
        pdf.recommendation_box(str(priority), title, body, steps)
        priority += 1

    if priority == 1:
        if warning_checks:
            pdf.body_text(
                "No critical configuration issues found. "
                "Review warnings above for potential improvements."
            )
        else:
            pdf.body_text(
                "No critical issues found. The cluster appears to be properly configured."
            )
        pdf.ln(5)


def _render_best_practices(pdf):
    """Render the best practices checklist."""
    pdf.chapter_title("Best Practices Checklist")

    best_practices = [
        (
            "STONITH/Fencing enabled",
            "Ensures data integrity during split-brain scenarios",
        ),
        ("Two-node quorum configured", "Proper quorum settings for 2-node clusters"),
        (
            "HANA System Replication active",
            "Synchronous or memory-sync replication mode",
        ),
        ("HA/DR hooks configured", "SAPHanaSR hooks for cluster awareness"),
        ("Resource timeouts set", "Appropriate timeouts for SAP HANA operations"),
        ("Monitoring enabled", "Integration with monitoring systems"),
        ("Backup strategy defined", "Regular backups and tested recovery"),
        ("Documentation updated", "Runbooks and procedures documented"),
    ]

    for practice, description in best_practices:
        pdf.set_font(FONT_SANS, "", 10)
        pdf.cell(8, 6, "[ ]")
        pdf.set_font(FONT_SANS, "B", 10)
        pdf.cell(70, 6, practice)
        pdf.set_font(FONT_SANS, "I", 9)
        pdf.set_text_color(*PdfColors.GRAY)
        pdf.cell(0, 6, description, new_x="LMARGIN", new_y="NEXT")
        pdf.set_text_color(*PdfColors.BLACK)


def _render_documentation_references(pdf, cluster_info):
    """Render the documentation references section."""
    pdf.ln(10)
    pdf.chapter_title("Documentation References")

    rhel_ver_str = cluster_info.get("rhel_version", "")
    rhel_major = 9
    match = re.search(r"(\d+)", str(rhel_ver_str))
    if match:
        rhel_major = int(match.group(1))
    doc_urls = get_redhat_doc_urls(rhel_major)

    references = [
        (
            "SAP HANA Administration Guide",
            "https://help.sap.com/docs/SAP_HANA_PLATFORM",
        ),
        (
            "SAP HANA System Replication",
            "https://help.sap.com/docs/SAP_HANA_PLATFORM/6b94445c94ae495c83a19646e7c3fd56",
        ),
        ("Red Hat HA Clusters", doc_urls["ha_clusters"]),
        ("Red Hat SAP Solutions", doc_urls["sap_solutions"]),
        ("Red Hat SAP HANA Scale-Up HA", doc_urls["sap_scale_up"]),
        ("Red Hat SAP HANA Scale-Out HA", doc_urls["sap_scale_out"]),
        ("Red Hat SAP HANA Multitarget DR", doc_urls["sap_multitarget_dr"]),
        ("Pacemaker Documentation", "https://clusterlabs.org/pacemaker/doc/"),
    ]

    for title, url in references:
        # F17 fallout (user report 2026-12-16): DejaVu renders wider
        # than the former Helvetica core font, so the fixed single-line
        # cells overflowed - titles ran into the URL column and the
        # long URLs clipped at the right page margin. Each reference
        # wraps within the full width now; nothing can clip, whatever
        # the glyphs or the URL length.
        pdf.set_font(FONT_SANS, "B", 9)
        pdf.multi_cell(0, 5, title, new_x="LMARGIN", new_y="NEXT")
        pdf.set_font(FONT_SANS, "", 8)
        pdf.set_text_color(*PdfColors.BLUE)
        pdf.multi_cell(0, 4.5, url, link=url)
        pdf.set_text_color(*PdfColors.BLACK)
        pdf.ln(2)
