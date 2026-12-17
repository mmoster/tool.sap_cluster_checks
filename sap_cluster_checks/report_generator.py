"""
PDF Report Generator for SAP HANA Cluster Health Check
Following Red Hat Documentation Style Guidelines

Public facade: the entry points (generate_health_check_report,
generate_report_from_yaml, load_unified_yaml_report) and the
compatibility re-exports (is_pdf_available, parse_pcmk_host_map).
Theme/layout lives in report.theme, section rendering in
report.sections.
"""

import sys
from datetime import datetime
from typing import Dict, List

import yaml as _yaml_module

from .report.theme import FPDF_AVAILABLE, HealthCheckPDF, PdfColors, is_pdf_available  # noqa: F401
from .report.sections import (  # noqa: F401
    _determine_cluster_running,
    _render_best_practices,
    _render_check_results,
    _render_cluster_configuration,
    _render_cluster_not_running_warning,
    _render_configured_resources,
    _render_data_source_info,
    _render_documentation_references,
    _render_executive_summary,
    _render_hana_db_status,
    _render_hana_not_managed_warning,
    _render_recommendations,
    parse_pcmk_host_map,
)


def _yaml_safe_load(stream):
    return _yaml_module.safe_load(stream)


# One naming scheme for analysis YAMLs, shared by the writer
# (steps.step_generate_report: '{YYYYMMDD_HHMMSS}_{cluster}.yaml') and
# every reader (review round 2, C34). The rerun 'packages missing'
# pre-check used to glob 'health_check_report_*.yaml' - a name the
# writer never wrote - so it could never see the last report and never
# detect package/command problems on reruns.
_ANALYSIS_YAML_GLOB = (
    "[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]_[0-9][0-9][0-9][0-9][0-9][0-9]_*.yaml"
)


def find_analysis_yamls(config_dir) -> list:
    """Analysis report YAMLs in config_dir, newest first.

    Only files following the writer's naming scheme
    ('{YYYYMMDD_HHMMSS}_{cluster}.yaml'). Config reference snapshots
    ('{ts}_{cluster}_config.yaml', timestamps too), state files
    (last_run_status.yaml, cluster_access_config.yaml) and unrelated
    YAMLs do NOT match - they are not analysis reports.
    """
    from pathlib import Path

    base = Path(config_dir)
    if not base.is_dir():
        return []
    matches = [
        f
        for f in base.glob(_ANALYSIS_YAML_GLOB)
        if f.is_file() and not f.name.endswith("_config.yaml")
    ]
    return sorted(matches, reverse=True)


def generate_health_check_report(  # pylint: disable=redefined-outer-name
    results: List[Dict],
    summary: Dict,
    cluster_info: Dict,
    output_path: str = None,
    install_status: Dict = None,
    verbose: bool = False,
) -> str:
    """Generate a PDF health check report."""
    if not FPDF_AVAILABLE:
        raise ImportError("PDF generation requires fpdf2. Install with: pip install fpdf2")

    # Secret redaction at the render seam (SEC-3): collected stonith
    # config can carry fence credentials; reports are clean by
    # enforcement, not by convention
    from . import executor

    results = executor.redact_secrets_deep(results)
    summary = executor.redact_secrets_deep(summary)
    cluster_info = executor.redact_secrets_deep(cluster_info)
    install_status = executor.redact_secrets_deep(install_status)

    cluster_name = cluster_info.get("cluster_name", "Unknown Cluster")
    nodes = cluster_info.get("nodes", [])

    # C27 (follow-up review): the page header used to show the RENDER
    # date; the body's "Analysis Date" row shows the analysis date. The
    # header uses the same derivation now (compact format for the
    # width-constrained header cell) - a re-render keeps the analysis
    # date on every page.
    from .report.sections import analysis_date_label

    pdf = HealthCheckPDF(
        cluster_name=cluster_name,
        report_date=analysis_date_label(
            cluster_info, now=lambda: datetime.now(), fmt="%Y-%m-%d %H:%M"
        ),
    )
    pdf.alias_nb_pages()
    pdf.add_page()

    _render_executive_summary(pdf, summary, cluster_info, install_status, cluster_name, nodes)
    _render_data_source_info(pdf, cluster_info)

    cluster_running = _determine_cluster_running(cluster_info, install_status)
    _render_cluster_not_running_warning(pdf, cluster_info, cluster_running)
    _render_hana_not_managed_warning(pdf, cluster_info)

    _render_cluster_configuration(pdf, cluster_info, nodes, verbose)
    _render_hana_db_status(pdf, cluster_info)
    _render_configured_resources(pdf, cluster_info)

    failed_checks, warning_checks = _render_check_results(pdf, results, cluster_running, verbose)
    _render_recommendations(pdf, failed_checks, warning_checks)

    _render_best_practices(pdf)
    _render_documentation_references(pdf, cluster_info)

    if output_path is None:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        output_path = f"health_check_report_{timestamp}.pdf"

    # Render to bytes and write with restrictive permissions (SEC-4):
    # the PDF can contain collected cluster output
    from .lib.utils import write_protected

    content = pdf.output()  # bytes in fpdf2
    write_protected(output_path, bytes(content))
    return output_path


def default_report_output(yaml_path: str, cluster_info: dict) -> str:
    """N8 (follow-up review 2026-12-17): the re-render default output -
    next to the input YAML (the results directory), named by the
    writer's scheme (cluster name + cluster_id). The old default was a
    CWD-relative 'health_check_report_<ts>.pdf'."""
    from datetime import datetime
    from pathlib import Path

    from .lib.menu import pdf_filename

    return str(
        Path(yaml_path).parent
        / pdf_filename(
            cluster_info.get("cluster_name") or "unknown",
            now=datetime.now(),
            cluster_id=cluster_info.get("cluster_id"),
        )
    )


def generate_report_from_yaml(
    yaml_path: str, output_path: str = None, verbose: bool = False
) -> str:
    """Render the PDF report from a saved analysis YAML.

    The single YAML-to-PDF path: the check flow writes the YAML first
    and renders from the file, and any saved report can be re-rendered
    on any system with the package + fpdf2 (offline transfer). The
    cluster info is EVERYTHING in the YAML except results, summary, and
    install_status - not a hand-maintained key list, which silently
    dropped new fields (node_hardware with its live-collected IPs was
    the first casualty).
    """
    with open(yaml_path, "r", encoding="utf-8") as f:
        data = _yaml_safe_load(f) or {}

    # E3 (review round 2): an empty file must be a clean error - the
    # old code either rendered a blank PDF (this function) or crashed
    # with a NoneType TypeError (load_unified_yaml_report)
    if not data:
        raise ValueError(f"Analysis YAML '{yaml_path}' is empty - nothing to render")
    if not isinstance(data, dict):
        raise ValueError(f"Analysis YAML '{yaml_path}' does not contain a YAML mapping")

    results = data.pop("results", [])
    summary = data.pop("summary", {})
    install_status = data.pop("install_status", None)
    cluster_info = data  # everything else IS the cluster info

    if output_path is None:
        # N8: see default_report_output
        output_path = default_report_output(yaml_path, cluster_info)

    return generate_health_check_report(
        results,
        summary,
        cluster_info,
        output_path,
        install_status,
        verbose=verbose,
    )


def load_unified_yaml_report(yaml_path: str) -> tuple:
    """
    Load report data from unified YAML format.

    This function supports both the new unified format (with version field)
    and the legacy format (only results and summary).

    Args:
        yaml_path: Path to YAML report file

    Returns:
        Tuple of (results, summary, cluster_info, install_status)
        - results: List of check result dicts
        - summary: Summary statistics dict
        - cluster_info: Cluster information dict for PDF generation
        - install_status: Installation status dict (or None)
    """
    import yaml

    with open(yaml_path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f)

    # E3 (review round 2): safe_load returns None for an empty file -
    # the old 'in data' check crashed with a NoneType TypeError
    if not data:
        raise ValueError(f"Analysis YAML '{yaml_path}' is empty - nothing to load")
    if not isinstance(data, dict):
        raise ValueError(f"Analysis YAML '{yaml_path}' does not contain a YAML mapping")

    # Check if this is the unified format (has version field)
    if "version" in data:
        # Unified format: cluster_info is EVERYTHING except the three
        # non-cluster keys - not a hand-maintained list, which silently
        # dropped new fields (node_hardware with its live-collected IPs
        # was the first casualty). generate_report_from_yaml is the
        # canonical path; this loader stays for the standalone CLI.
        data = dict(data)  # do not mutate the caller's view
        results = data.pop("results", [])  # pylint: disable=redefined-outer-name
        summary = data.pop("summary", {})  # pylint: disable=redefined-outer-name
        install_status = data.pop("install_status", None)  # pylint: disable=redefined-outer-name
        data.pop("version", None)
        cluster_info = data  # pylint: disable=redefined-outer-name

        return results, summary, cluster_info, install_status

    # Legacy format - only has results and summary
    results = data.get("results", [])
    summary = data.get("summary", {})

    # Build minimal cluster_info
    cluster_info = {
        "cluster_name": "Unknown",
        "nodes": [],
        "cluster_type": "Scale-Up",
        "data_source": "Legacy YAML report",
    }

    return results, summary, cluster_info, None


def main(argv=None):
    """Standalone mode - convert YAML to PDF.

    Entry: python -m sap_cluster_checks.report_generator (running the
    FILE directly breaks the relative imports - the E8 rule from
    lib.utils applies here too).
    """
    import argparse

    parser = argparse.ArgumentParser(
        description="Generate PDF health check report from YAML",
        epilog="""
Examples:
  # Generate PDF from unified YAML report
  python -m sap_cluster_checks.report_generator 20260410_120000_mycluster.yaml

  # Generate PDF with custom output path
  python -m sap_cluster_checks.report_generator report.yaml -o custom_report.pdf

  # Generate demo PDF (no YAML input)
  python -m sap_cluster_checks.report_generator --demo
        """,
    )
    parser.add_argument("yaml_report", nargs="?", help="YAML report file to convert to PDF")
    parser.add_argument("-o", "--output", help="Output PDF path")
    parser.add_argument(
        "--cluster",
        default="Test Cluster",
        help="Cluster name (for legacy YAML or demo)",
    )
    parser.add_argument(
        "--nodes",
        nargs="+",
        default=["node1", "node2"],
        help="Node names (for legacy YAML or demo)",
    )
    parser.add_argument("--demo", action="store_true", help="Generate a demo PDF with sample data")

    args = parser.parse_args(argv)

    install_status = None

    if args.yaml_report:
        # Load from YAML using unified loader
        results, summary, cluster_info, install_status = load_unified_yaml_report(args.yaml_report)

        # Override cluster name and nodes if provided via CLI
        if args.cluster != "Test Cluster":
            cluster_info["cluster_name"] = args.cluster
        if args.nodes != ["node1", "node2"]:
            cluster_info["nodes"] = args.nodes

        print(f"Loaded report from: {args.yaml_report}")
        print(f"  Cluster: {cluster_info.get('cluster_name', 'Unknown')}")
        print(f"  Data source: {cluster_info.get('data_source', 'Unknown')}")
        print(
            f"  Checks: {summary.get('total', 0)} total, {summary.get('passed', 0)} passed, {summary.get('failed', 0)} failed"
        )

    elif args.demo:
        # Demo data
        results = [
            {
                "check_id": "CHK_NODE_STATUS",
                "description": "Verify all cluster nodes are online",
                "status": "PASSED",
                "severity": "CRITICAL",
                "node": "cluster",
            },
            {
                "check_id": "CHK_STONITH_CONFIG",
                "description": "Verify STONITH/fencing is configured",
                "status": "FAILED",
                "severity": "WARNING",
                "message": "No STONITH resources configured",
                "node": "cluster",
            },
            {
                "check_id": "CHK_HANA_INSTALLED",
                "description": "Check if SAP HANA is installed",
                "status": "FAILED",
                "severity": "INFO",
                "message": "SAP HANA not installed",
                "node": "node1",
            },
        ]
        summary = {
            "total": 3,
            "passed": 1,
            # F18 (external audit 2026-12-16): both demo findings are
            # warning findings (FAILED + WARNING/INFO severity) - the
            # shared partition puts them into warnings. The old
            # 'failed: 2' printed 'Failed: 2' over an empty Failed
            # Checks section next to 'No critical issues found'.
            "failed": 0,
            "critical_count": 0,
            "warning_count": 2,
        }
        cluster_info = {
            "cluster_name": args.cluster,
            "nodes": args.nodes,
            "cluster_type": "Scale-Up",
            "data_source": "Demo data",
        }
        print("Generating demo PDF report...")

    else:
        parser.print_help()
        print("\nError: Please provide a YAML report file or use --demo")
        sys.exit(1)

    if args.yaml_report and not args.output:
        # N8 (follow-up review 2026-12-17): the default output lands
        # next to the input YAML (the results directory) with the
        # writer's naming - computed AFTER the --cluster/--nodes
        # overrides above
        args.output = default_report_output(args.yaml_report, cluster_info)

    output = generate_health_check_report(
        results, summary, cluster_info, args.output, install_status
    )
    print(f"PDF report generated: {output}")


if __name__ == "__main__":
    main()
