"""Interactive post-run menu (Stage 5c of the consolidation).

The menu shown when a health check found issues: install status, rerun,
run on different hosts, save the PDF, reset the configuration.
Everything the loop needs arrives in a MenuContext - this module never
imports cli, and the PDF branches render from the saved report YAML
(the single render path; the former in-memory reassembly could diverge
from the file).
"""

import os
import re
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path


class MenuContext:
    """Everything the post-run menu loop needs from main().

    new_check is a factory (hosts_file -> ClusterHealthCheck) so the
    'run on different hosts' path can build a fresh instance without
    importing the class here; cleanup and open_pdf are callables for
    the same reason.
    """

    def __init__(self):
        self.health_check = None
        self.config_dir = None
        self.generate_pdf = False
        self.verbose_pdf = False
        self.skip_steps = []
        self.exit_code = 1
        self.new_check = None      # callable: hosts_file -> ClusterHealthCheck
        self.cleanup = lambda: None
        self.open_pdf = lambda pdf: None


def show_interactive_menu(ctx):
    """Show interactive menu and return user choice."""
    print("\n" + "=" * 63)
    print(" What would you like to do next?")
    print("=" * 63)
    print("  [1] Show installation status (-i)  [default]")
    print("  [2] Rerun health check")
    print("  [3] Run on different hosts")
    print("  [4] Show configuration")
    if ctx.generate_pdf:
        print("  [5] Save PDF report (custom filename)")
    else:
        print("  (5) Save PDF report (requires fpdf2)")
    print("  [6] Show suggestions")
    print("  [7] Reset configuration (delete cached discovery)")
    if ctx.generate_pdf:
        print("  [q] Save PDF and quit")
    else:
        print("  [q] Quit")
    print("-" * 63)
    try:
        import select as _select
        import sys

        sys.stdout.write("  Enter choice [1-7/q] (auto-quit in 20s): ")
        sys.stdout.flush()
        ready, _wlist, _xlist = _select.select([sys.stdin], [], [], 20)
        if ready:
            choice = sys.stdin.readline().strip().lower()
            return choice if choice else "1"  # Default to installation status
        if ctx.generate_pdf:
            print("\n  No response, saving PDF and exiting.")
        else:
            print("\n  No response, exiting.")
        return "q"
    except (EOFError, KeyboardInterrupt):
        return "q"


def _render_pdf_from_saved_yaml(ctx, pdf_file):
    """Render the PDF from the saved report YAML - the single path."""
    from ..report_generator import generate_report_from_yaml

    if not getattr(ctx.health_check, "last_report_yaml", None):
        print(
            "\n  [ERROR] No report YAML from this run "
            "(was the report step skipped?)"
        )
        return False
    generate_report_from_yaml(
        str(ctx.health_check.last_report_yaml),
        output_path=str(pdf_file),
        verbose=ctx.verbose_pdf,
    )
    return True


def _default_pdf_path(ctx):
    """Timestamped default PDF path named after the cluster."""
    cluster_name = "(unknown)"
    hc = ctx.health_check
    if hc.access_config and hc.access_config.clusters:
        for cname in hc.access_config.clusters.keys():
            if cname != "(unknown)":
                cluster_name = cname
                break
    cluster_name_safe = re.sub(r"[^\w\-]", "_", cluster_name)
    pdf_timestamp = datetime.now().strftime("%Y%m%d")
    pdf_time = datetime.now().strftime("%H%M")
    return hc.config_dir / (
        f"{pdf_timestamp}_health_check_report_{cluster_name_safe}_{pdf_time}.pdf"
    )


def run_menu_loop(ctx) -> int:
    """Run the post-run interactive menu; returns the final exit code."""
    exit_code = ctx.exit_code

    while True:
        choice = show_interactive_menu(ctx)

        if choice in ("1", "i"):
            # Show installation status
            ctx.health_check.print_dynamic_install_guide()
        elif choice in ("2", "r"):
            # Rerun health check
            print("\n" + "=" * 63)
            print(" Rerunning health check...")
            print("=" * 63)
            exit_code = ctx.health_check.run_all_checks(
                force_rediscover=False, skip_steps=ctx.skip_steps
            )
        elif choice in ("3", "h"):
            # Run on different hosts
            try:
                new_hosts = input("  Enter hostnames (space-separated): ").strip()
                if new_hosts:
                    host_list = new_hosts.split()
                    print(f"\n  Running health check on: {', '.join(host_list)}")
                    print("=" * 63)

                    # Create temporary hosts file
                    with tempfile.NamedTemporaryFile(
                        mode="w", suffix=".txt", delete=False
                    ) as tmp:
                        tmp.write("\n".join(host_list))
                        tmp_hosts_path = tmp.name

                    try:
                        # Create new health check instance with new hosts
                        # (the factory forces rediscovery via cluster_name=None)
                        new_health_check = ctx.new_check(tmp_hosts_path)
                        # Run health check with force rediscovery
                        exit_code = new_health_check.run_all_checks(
                            force_rediscover=True, skip_steps=ctx.skip_steps
                        )
                        # Update reference for subsequent menu options
                        ctx.health_check = new_health_check
                    finally:
                        # Clean up temp file
                        try:
                            os.unlink(tmp_hosts_path)
                        except Exception:
                            pass
            except (EOFError, KeyboardInterrupt):
                print("\n  Cancelled.")
        elif choice in ("4", "c"):
            # Show configuration
            from .config_display import show_config

            show_config(
                ctx.health_check.config_dir / "cluster_access_config.yaml"
            )
        elif choice in ("5", "p"):
            # Save PDF report with custom filename
            if not ctx.generate_pdf:
                print("\n  [INFO] PDF reports not available (fpdf2 not installed)")
                continue
            if not ctx.health_check.check_results:
                print(
                    "\n  [WARN] No health check results available. Run a health check first."
                )
                continue
            try:
                default_name = _default_pdf_path(ctx).name
                print(f"\n  Default filename: {default_name}")
                custom_name = input(
                    "  Enter filename (or press Enter for default): "
                ).strip()

                if custom_name:
                    # Ensure .pdf extension
                    if not custom_name.lower().endswith(".pdf"):
                        custom_name += ".pdf"
                    pdf_file = ctx.health_check.config_dir / custom_name
                else:
                    pdf_file = _default_pdf_path(ctx)

                # Render from the saved report YAML - the single path
                if _render_pdf_from_saved_yaml(ctx, pdf_file):
                    print(f"\n  PDF report saved: {pdf_file}")
                    print("  Goodbye!")
                    break

            except ImportError:
                print("\n  [ERROR] PDF generation requires fpdf2")
                print("         Install with: pip install fpdf2")
                print("         Or run with --no-pdf to skip PDF generation")
            except (EOFError, KeyboardInterrupt):
                print("\n  Cancelled.")
            except Exception as e:
                print(f"\n  [ERROR] PDF generation failed: {e}")
        elif choice in ("6", "s"):
            # Show suggestions
            print("\n  Available suggestion topics:")
            print("    [1] install   - Full installation guide")
            print("    [2] access    - Access discovery help")
            print("    [3] config    - Cluster configuration")
            print("    [4] pacemaker - Pacemaker/Corosync")
            print("    [5] sap       - SAP HANA configuration")
            print("    [a] all       - Show all suggestions")
            print("    [q] back      - Return to main menu")
            try:
                topic = input("\n  Select topic: ").strip().lower()
                topic_map = {
                    "1": "install",
                    "2": "access",
                    "3": "config",
                    "4": "pacemaker",
                    "5": "sap",
                }
                from .installation import print_suggestions

                rhel_major = ctx.health_check._get_rhel_major()  # pylint: disable=protected-access
                if topic in topic_map:
                    print_suggestions(topic_map[topic], rhel_major)
                elif topic in ["install", "access", "config", "pacemaker", "sap"]:
                    print_suggestions(topic, rhel_major)
                elif topic in ("a", "all"):
                    for t in ["install", "access", "config", "pacemaker", "sap"]:
                        print_suggestions(t, rhel_major)
                elif topic in ("q", "back", ""):
                    pass  # Return to main menu
                else:
                    print(f"  Unknown topic: {topic}")
            except (EOFError, KeyboardInterrupt):
                pass
        elif choice in ("7", "d"):
            # Reset/delete configuration
            config_file = (
                ctx.health_check.config_dir / "cluster_access_config.yaml"
            )
            if config_file.exists():
                try:
                    confirm = (
                        input(
                            "  Delete saved configuration? This will force fresh discovery. [y/N]: "
                        )
                        .strip()
                        .lower()
                    )
                    if confirm in ("y", "yes"):
                        config_file.unlink()
                        print("  Configuration deleted.")
                        print("\n  To rediscover, run:")
                        print("    ./sap_cluster_checks.py <hostname>")
                        print("    ./sap_cluster_checks.py -s sosreports/")
                    else:
                        print("  Cancelled.")
                except (EOFError, KeyboardInterrupt):
                    print("\n  Cancelled.")
            else:
                print("  No configuration file found.")
        elif choice in ("q", "quit", "exit"):
            # Save PDF before quitting (if available)
            if ctx.generate_pdf and ctx.health_check.check_results:
                try:
                    pdf_file = _default_pdf_path(ctx)
                    # Render from the saved report YAML - the single path
                    if _render_pdf_from_saved_yaml(ctx, pdf_file):
                        print(f"\n  PDF report saved: {pdf_file}")
                        ctx.open_pdf(pdf_file)
                except Exception as e:
                    print(f"\n  [WARN] Could not save PDF: {e}")
            print("  Goodbye!")
            break
        else:
            print(f"  Invalid choice: {choice}")

    ctx.cleanup()
    return exit_code
