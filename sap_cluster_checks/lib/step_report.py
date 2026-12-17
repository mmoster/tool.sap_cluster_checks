"""Report step: write the analysis YAML and render the PDF from it.

Split out of lib/steps.py (review plan V2). The YAML written here is
the central artifact; the PDF is always rendered from that file.
"""

from datetime import datetime
import logging

import yaml

from .. import executor
from ..access.cluster_id import id_suffix, report_file_identity
from ..rules.engine import CheckStatus
from .run_summary import summarize_check_results
from .utils import Spinner, write_protected

logger = logging.getLogger(__name__)


def step_generate_report(check) -> bool:
    """
    Step 5: Generate final report.
    Summarizes all check results and optionally saves to file.
    """
    print("\n" + "=" * 63)
    print(" STEP 5: Health Check Report")
    print("=" * 63)

    check._debug_print("Generating report...")
    check._debug_print(f"Total results collected: {len(check.check_results)}")

    if not check.check_results:
        print("[INFO] No check results to report")
        return True

    # Summary statistics - single definition shared with the report
    # (review round 2, C28)
    counts = summarize_check_results(check.check_results)
    total = counts["total"]
    passed = counts["passed"]
    failed = counts["failed"]
    skipped = counts["skipped"]
    errors = counts["errors"]
    critical_failures = counts["critical_failures"]
    warnings = counts["warnings"]

    # Cluster info summary
    if check._detected_topology or check._detected_arch_type:
        topo = check._detected_topology or "unknown"
        print(f"\n  HANA Landscape:      {topo}")
        print(f"  Resource Agent:      {check.get_resource_agent_label()}")

    print(f"\n  Total Checks Run:    {total}")
    print(f"  Passed:              {passed}")
    print(f"  Failed:              {failed}")
    print(f"    - Critical:        {len(critical_failures)}")
    print(f"    - Warning:         {len(warnings)}")
    print(f"  Skipped:             {skipped}")
    print(f"  Errors:              {errors}")

    if skipped:
        skipped_results = [r for r in check.check_results if r.status == CheckStatus.SKIPPED]
        print("\n  SKIPPED CHECKS:")
        for r in skipped_results:
            reason = r.message or "no reason given"
            node_str = f" ({r.node})" if r.node and r.node != "all" else ""
            print(f"    [SKIP] {r.check_id}{node_str}: {reason}")

    if critical_failures:
        print("\n  CRITICAL FAILURES:")
        for r in critical_failures:
            node_str = f" ({r.node})" if r.node else ""
            print(f"    [CRIT] {r.check_id}{node_str}")
            print(f"           {r.message}")
            if check.verbosity >= 2 and r.details:
                parsed = r.details.get("parsed", {})
                for k, v in parsed.items():
                    print(f"           {k}: {v}")

    if warnings:
        print("\n  WARNINGS:")
        for r in warnings[:10]:
            node_str = f" ({r.node})" if r.node else ""
            print(f"    [WARN] {r.check_id}{node_str}: {r.message}")
            if check.verbosity >= 2 and r.details:
                parsed = r.details.get("parsed", {})
                for k, v in parsed.items():
                    print(f"           {k}: {v}")
        if len(warnings) > 10:
            print(f"    ... and {len(warnings) - 10} more warnings")

    if check.verbosity >= 1:
        passed_results = [r for r in check.check_results if r.status == CheckStatus.PASSED]
        if passed_results:
            print("\n  PASSED CHECKS:")
            for r in passed_results:
                node_str = f" ({r.node})" if r.node and r.node != "all" else ""
                print(f"    [OK]   {r.check_id}{node_str}: {r.message}")
                if check.verbosity >= 2 and r.details:
                    parsed = r.details.get("parsed", {})
                    for k, v in parsed.items():
                        print(f"           {k}: {v}")

    # Build unified report data using single source of truth
    # Use pre-computed summary to avoid recalculating
    summary = {
        "total": total,
        "passed": passed,
        "failed": failed,
        "skipped": skipped,
        "errors": errors,
        "critical_count": len(critical_failures),
        "warning_count": len(warnings),
    }

    # Use cluster_name override if explicitly set
    cluster_name_override = check.cluster_name if check.cluster_name else None
    # ONE timestamp for the whole run (review round 2, C32): the YAML
    # filename, the PDF filename and the data's timestamp field all
    # come from this single datetime.now() - the previous three
    # independent calls could straddle a minute boundary
    run_dt = datetime.now()
    report_data = check._build_cluster_report_data(
        cluster_name=cluster_name_override,
        summary=summary,
        analysis_timestamp=run_dt.isoformat(),
    )

    # Sanitize the file identity for filenames. Report filenames always
    # carry the cluster name AND the cluster_id as the '_hc_{hash8}'
    # suffix (multi-cluster work instruction 2026-12-17, user decision:
    # 'hc' marker, ID always) - e.g.
    # 20261217_121056_hana2_hc_1a2b3c4d.yaml. The YAML's internal
    # cluster_name keeps the plain name.
    file_name, file_cluster_id = report_data.cluster_name, None
    if check.access_config and getattr(check.access_config, "clusters", None):
        file_name, file_cluster_id = report_file_identity(check.access_config.clusters)
    if not file_name or file_name == "(unknown)":
        file_name = "unknown"
    cluster_name_safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in file_name)
    file_suffix = id_suffix(file_cluster_id)

    # Save unified report to YAML with format: YYYYMMDD_HHMMSS_clustername_hc_id.yaml
    timestamp = run_dt.strftime("%Y%m%d_%H%M%S")
    report_file = check.config_dir / f"{timestamp}_{cluster_name_safe}{file_suffix}.yaml"

    # Serialize unified data to YAML (secrets redacted: sosreports can
    # carry fence credentials in collected stonith config output).
    # Deep-redact BEFORE serializing: redacting the serialized text
    # would also rewrite YAML keys (hacluster_password: x ->
    # hacluster_password=x) and corrupt the document.
    yaml_data = executor.redact_secrets_deep(report_data.to_dict())
    write_protected(report_file, yaml.dump(yaml_data, default_flow_style=False, sort_keys=False))

    print(f"\n  Report saved: {report_file}")

    # Remember the report file - the healthy-exit render and the
    # interactive menu render FROM this YAML (single source of truth)
    check.last_report_yaml = report_file

    # Generate PDF report if requested (fpdf2 availability checked at startup).
    # ONE way only: render from the YAML file just written - the
    # on-disk analysis and the PDF can never diverge, and offline
    # rendering uses the identical path.
    if check.generate_pdf:
        try:
            from ..report_generator import generate_report_from_yaml

            # PDF filename format:
            # YYYYMMDD_health_check_report_clustername_HHMM_hc_id.pdf
            # Same run timestamp as the data and the YAML filename (C32)
            pdf_timestamp = run_dt.strftime("%Y%m%d")
            pdf_time = run_dt.strftime("%H%M")
            pdf_file = (
                check.config_dir
                / f"{pdf_timestamp}_health_check_report_{cluster_name_safe}_{pdf_time}{file_suffix}.pdf"
            )

            # Use spinner for PDF generation (can take a while in verbose mode)
            with Spinner("Generating PDF report"):
                generate_report_from_yaml(
                    str(report_file),
                    output_path=str(pdf_file),
                    verbose=check.verbose_pdf,
                )
            check.last_pdf_file = pdf_file  # tracked for auto-open
            print(f"  PDF report: {pdf_file}")
        except Exception as e:
            print(f"  [WARN] PDF generation failed: {e}")

    # Report generation always succeeds if we get here - the report was
    # written.  Health-check *content* (pass/fail) is conveyed via the
    # per-step summaries, not via this return value.
    return True
