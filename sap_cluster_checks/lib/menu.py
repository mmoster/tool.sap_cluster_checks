"""Interactive post-run menu (Stage 5c of the consolidation).

The menu shown when a health check found issues: install status, rerun,
run on different hosts, save the PDF, reset the configuration.
Everything the loop needs arrives in a MenuContext - this module never
imports cli, and the PDF branches render from the saved report YAML
(the single render path; the former in-memory reassembly could diverge
from the file).

Structure (humble-object): the pure decision/naming logic is in
module-level functions (pdf_filename, first_cluster_name,
resolve_suggestion_topic) that take explicit arguments and no I/O;
run_menu_loop stays the thin shell that owns input()/print().
"""

from __future__ import annotations

import os
import re
import tempfile
from datetime import datetime
import logging
from pathlib import Path

from .utils import prompt_choice
from ..access.cluster_id import id_suffix, report_file_identity

logger = logging.getLogger(__name__)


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
        self.new_check = None  # callable: hosts_file -> ClusterHealthCheck
        self.cleanup = lambda: None
        self.open_pdf = lambda pdf: None


def show_interactive_menu(ctx):
    """Show interactive menu and return user choice."""
    print("\n" + "=" * 63)
    print(" What would you like to do next?")
    print("=" * 63)
    print("  [1] Show installation status (-i)")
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
        print("  [p] Save PDF and quit")
    print("  [q] Quit  [default]")
    print("-" * 63)
    try:
        import select as _select
        import sys

        sys.stdout.write("  Enter choice [1-7/p/q] (auto-quit in 20s): ")
        sys.stdout.flush()
        ready, _wlist, _xlist = _select.select([sys.stdin], [], [], 20)
        if ready:
            # '' means EOF (closed stdin) - quit, do not spin on the default
            return normalize_menu_line(sys.stdin.readline())
        if ctx.generate_pdf:
            print("\n  No response, saving PDF and exiting.")
            return "p"
        print("\n  No response, exiting.")
        return "q"
    except (EOFError, KeyboardInterrupt, ValueError, OSError):
        # ValueError/OSError covers io.UnsupportedOperation: pytest and
        # pipelines replace stdin with pseudofiles select() cannot handle
        return "q"


def pdf_filename(cluster_name: str, now: datetime = None, cluster_id: str = None) -> str:
    """Pure: the timestamped report PDF filename for a cluster name.

    Sanitizes the cluster name to filename-safe characters. Empty,
    None, and the '(unknown)' placeholder all become 'unknown' - the
    parentheses could never survive sanitization (pre-existing defect:
    the old code produced ..._report__unknown__HHMM.pdf).

    The cluster_id is always embedded as the '_hc_{hash8}' suffix
    (multi-cluster work instruction 2026-12-17, user decision: 'hc'
    marker, ID always) - the PDF names its cluster even when another
    cluster shares the name.
    """
    name = cluster_name if cluster_name and cluster_name != "(unknown)" else "unknown"
    cluster_name_safe = re.sub(r"[^\w\-]", "_", name)
    ts = now or datetime.now()
    return (
        f"{ts:%Y%m%d}_health_check_report_{cluster_name_safe}_{ts:%H%M}{id_suffix(cluster_id)}.pdf"
    )


def first_cluster_name(health_check) -> str:
    """Pure: the display name of the run's cluster from an access
    config (multi-cluster work instruction 2026-12-17: display name,
    never the cluster_id key)."""
    if health_check.access_config and health_check.access_config.clusters:
        return report_file_identity(health_check.access_config.clusters)[0]
    return "(unknown)"


def first_cluster_id(health_check) -> str:
    """Pure: the cluster_id of the run's cluster from an access config."""
    if health_check.access_config and health_check.access_config.clusters:
        return report_file_identity(health_check.access_config.clusters)[1]
    return None


def resolve_suggestion_topic(topic: str):
    """Pure: map a suggestion-menu input to topic names.

    Returns a list of topic names to print, [] for 'back to menu',
    or None for an unknown topic.
    """
    topic_map = {
        "1": "install",
        "2": "access",
        "3": "config",
        "4": "pacemaker",
        "5": "sap",
    }
    all_topics = ["install", "access", "config", "pacemaker", "sap"]
    if topic in topic_map:
        return [topic_map[topic]]
    if topic in all_topics:
        return [topic]
    if topic in ("a", "all"):
        return all_topics
    if topic in ("q", "back", ""):
        return []
    return None


def normalize_menu_line(line: str) -> str:
    """Pure: map a raw menu input line to a menu choice.

    '' (readline at EOF: closed stdin, non-interactive pipeline) and a
    blank line (user pressed Enter) both quit - the default action is
    'q', consistent with the 20s auto-quit. Defaulting Enter to the
    installation status (finding 28) made impatient Enter-presses
    re-run option 1 repeatedly.
    """
    if not line:
        return "q"
    choice = line.strip().lower()
    return choice if choice else "q"


def _render_pdf_from_saved_yaml(ctx, pdf_file):
    """Render the PDF from the saved report YAML - the single path."""
    from ..report_generator import generate_report_from_yaml

    if not getattr(ctx.health_check, "last_report_yaml", None):
        print("\n  [ERROR] No report YAML from this run (was the report step skipped?)")
        return False
    generate_report_from_yaml(
        str(ctx.health_check.last_report_yaml),
        output_path=str(pdf_file),
        verbose=ctx.verbose_pdf,
    )
    return True


def _default_pdf_path(ctx):
    """Timestamped default PDF path named after the cluster (with the
    always-present cluster_id suffix)."""
    hc = ctx.health_check
    return hc.config_dir / pdf_filename(first_cluster_name(hc), cluster_id=first_cluster_id(hc))


def _menu_install_guide(ctx):
    """[1/i] installation status/guide (loops). Verbatim from
    run_menu_loop (M2, five-pillar review)."""
    ctx.health_check.print_dynamic_install_guide()
    return "loop", None


def _menu_rerun(ctx):
    """[2/r] rerun the health check (loops with the new exit code)."""
    print("\n" + "=" * 63)
    print(" Rerunning health check...")
    print("=" * 63)
    code = ctx.health_check.run_all_checks(force_rediscover=False, skip_steps=ctx.skip_steps)
    return "loop", code


def _menu_new_hosts(ctx):
    """[3/h] run on different hosts (loops)."""
    new_hosts = prompt_choice("  Enter hostnames (space-separated): ")
    if new_hosts is None:
        return "loop", None
    try:
        if new_hosts:
            host_list = new_hosts.split()
            print(f"\n  Running health check on: {', '.join(host_list)}")
            print("=" * 63)

            # Create temporary hosts file
            with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as tmp:
                tmp.write("\n".join(host_list))
                tmp_hosts_path = tmp.name

            try:
                # Create new health check instance with new hosts
                # (the factory forces rediscovery via cluster_name=None)
                new_health_check = ctx.new_check(tmp_hosts_path)
                # Run health check with force rediscovery
                code = new_health_check.run_all_checks(
                    force_rediscover=True, skip_steps=ctx.skip_steps
                )
                # Update reference for subsequent menu options
                ctx.health_check = new_health_check
                return "loop", code
            finally:
                # Clean up temp file
                try:
                    os.unlink(tmp_hosts_path)
                except Exception as e:  # noqa: BLE001 - E1-Rest: swallowed, but visible
                    logger.debug("removing temp hosts file failed: %s", e)
    except (EOFError, KeyboardInterrupt):
        print("\n  Cancelled.")
    return "loop", None


def _menu_show_config(ctx):
    """[4/c] show the saved configuration (loops)."""
    from ..access.config_display import show_config

    show_config(ctx.health_check.config_dir / "cluster_access_config.yaml")
    return "loop", None


def _menu_save_pdf(ctx):
    """[5] save a PDF report with a custom filename (exits when saved).

    The custom name is clamped to its file name (M5: '../../x.pdf'
    used to escape config_dir)."""
    if not ctx.generate_pdf:
        print("\n  [INFO] PDF reports not available (fpdf2 not installed)")
        return "loop", None
    if not ctx.health_check.check_results:
        print("\n  [WARN] No health check results available. Run a health check first.")
        return "loop", None
    default_name = _default_pdf_path(ctx).name
    print(f"\n  Default filename: {default_name}")
    custom_name = prompt_choice("  Enter filename (or press Enter for default): ")
    if custom_name is None:
        return "loop", None

    try:
        if custom_name:
            # Ensure .pdf extension
            if not custom_name.lower().endswith(".pdf"):
                custom_name += ".pdf"
            pdf_file = ctx.health_check.config_dir / Path(custom_name).name
        else:
            pdf_file = _default_pdf_path(ctx)

        # Render from the saved report YAML - the single path
        if _render_pdf_from_saved_yaml(ctx, pdf_file):
            print(f"\n  PDF report saved: {pdf_file}")
            print("  Goodbye!")
            return "exit", None

    except ImportError:
        print("\n  [ERROR] PDF generation requires fpdf2")
        print("         Install with: pip install fpdf2")
        print("         Or run with --no-pdf to skip PDF generation")
    except (EOFError, KeyboardInterrupt):
        print("\n  Cancelled.")
    except Exception as e:  # noqa: BLE001 - the boundary prints below
        print(f"\n  [ERROR] PDF generation failed: {e}")
    return "loop", None


def _menu_suggestions(ctx):
    """[6/s] show suggestion topics (loops)."""
    print("\n  Available suggestion topics:")
    print("    [1] install   - Full installation guide")
    print("    [2] access    - Access discovery help")
    print("    [3] config    - Cluster configuration")
    print("    [4] pacemaker - Pacemaker/Corosync")
    print("    [5] sap       - SAP HANA configuration")
    print("    [a] all       - Show all suggestions")
    print("    [q] back      - Return to main menu")
    topic = prompt_choice("\n  Select topic: ")
    if topic is None:
        return "loop", None
    try:
        from .installation import print_suggestions

        rhel_major = ctx.health_check._get_rhel_major()  # pylint: disable=protected-access
        topics = resolve_suggestion_topic(topic.lower())
        if topics is None:
            print(f"  Unknown topic: {topic}")
        else:
            for t in topics:
                print_suggestions(t, rhel_major)
    except (EOFError, KeyboardInterrupt):
        pass
    return "loop", None


def _menu_delete_config(ctx):
    """[7/d] reset/delete the saved configuration (loops)."""
    config_file = ctx.health_check.config_dir / "cluster_access_config.yaml"
    if config_file.exists():
        confirm = prompt_choice(
            "  Delete saved configuration? This will force fresh discovery. [y/N]: "
        )
        if confirm is None:
            return "loop", None
        if confirm.lower() in ("y", "yes"):
            config_file.unlink()
            print("  Configuration deleted.")
            print("\n  To rediscover, run:")
            print("    ./sap_cluster_checks.py <hostname>")
            print("    ./sap_cluster_checks.py -s sosreports/")
        else:
            print("  Cancelled.")
    else:
        print("  No configuration file found.")
    return "loop", None


def _menu_pdf_quit(ctx):
    """[p/pdf] save the default PDF and quit (finding 29)."""
    if ctx.generate_pdf and ctx.health_check.check_results:
        try:
            pdf_file = _default_pdf_path(ctx)
            # Render from the saved report YAML - the single path
            if _render_pdf_from_saved_yaml(ctx, pdf_file):
                print(f"\n  PDF report saved: {pdf_file}")
                ctx.open_pdf(pdf_file)
        except Exception as e:  # noqa: BLE001 - the boundary prints below
            print(f"\n  [WARN] Could not save PDF: {e}")
    print("  Goodbye!")
    return "exit", None


def _menu_quit(ctx):
    """[q/quit/exit] quit without saving the PDF (finding 29)."""
    print("  Goodbye!")
    return "exit", None


# THE menu table (M2): each handler returns ("loop"|"exit", exit code
# or None to keep the current one); a new entry is a table row, not
# another elif in a 12-level nest.
_MENU_HANDLERS = (
    (("1", "i"), _menu_install_guide),
    (("2", "r"), _menu_rerun),
    (("3", "h"), _menu_new_hosts),
    (("4", "c"), _menu_show_config),
    (("5",), _menu_save_pdf),
    (("6", "s"), _menu_suggestions),
    (("7", "d"), _menu_delete_config),
    (("p", "pdf"), _menu_pdf_quit),
    (("q", "quit", "exit"), _menu_quit),
)


def run_menu_loop(ctx) -> int:
    """Run the post-run interactive menu; returns the final exit code.

    M2 (five-pillar review): the choice dispatch is the _MENU_HANDLERS
    table; the loop only routes actions and carries the exit code.
    """
    exit_code = ctx.exit_code

    while True:
        choice = show_interactive_menu(ctx)

        handler = next((h for keys, h in _MENU_HANDLERS if choice in keys), None)
        if handler is None:
            print(f"  Invalid choice: {choice}")
            continue

        action, code = handler(ctx)
        if code is not None:
            exit_code = code
        if action == "exit":
            break

    ctx.cleanup()
    return exit_code
