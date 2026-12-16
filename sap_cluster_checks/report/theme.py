"""PDF theme and layout engine (extracted from report_generator.py).

Red Hat brand colors (PdfColors) and the HealthCheckPDF FPDF subclass
(headers, footers, section titles, badges) - everything that defines
how a report looks, independent of what it contains.
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from typing import Dict, List

logger = logging.getLogger(__name__)

# fpdf2 is optional - PDF generation will be skipped if not available
FPDF_AVAILABLE = False
try:
    from fpdf import FPDF, XPos, YPos

    FPDF_AVAILABLE = True
except ImportError:
    # Create a dummy base class so the module can be imported
    class FPDF:
        """Dummy FPDF class when fpdf2 is not installed."""

        def __init__(self, *args, **kwargs):  # pylint: disable=redefined-outer-name
            raise ImportError("PDF generation requires fpdf2. Install with: pip install fpdf2")

    # Only referenced inside PDF generation, which is guarded by FPDF_AVAILABLE
    XPos = YPos = None


def is_pdf_available() -> bool:
    """Check if PDF generation is available (fpdf2 installed)."""
    return FPDF_AVAILABLE


# F17 (external audit 2026-12-16): fpdf2's core fonts ("helvetica",
# "courier") encode Latin-1 only - one em-dash, typographic quote or
# localized pcs message in an evidence field raised
# FPDFUnicodeEncodingException at the end of the run and threw away
# the whole report (user decision 2026-12-16: embed a Unicode font).
# The report uses the free Unicode faces below (DejaVu Sans, SIL-style
# permissive licenses shipped next to them in report/fonts/). fpdf2
# refuses to override core font names, so the call sites use the new
# family names; fpdf2 embeds only the used glyphs, keeping the PDFs
# small while the wheel carries the full faces (~2.4 MB).
FONT_SANS = "DejaVu"
FONT_MONO = "LiberationMono"
FONT_DIR = Path(__file__).parent / "fonts"

_UNICODE_FACES = [
    (FONT_SANS, "", "DejaVuSans.ttf"),
    (FONT_SANS, "B", "DejaVuSans-Bold.ttf"),
    (FONT_SANS, "I", "DejaVuSans-Oblique.ttf"),
    (FONT_MONO, "", "LiberationMono-Regular.ttf"),
]


def register_unicode_fonts(pdf) -> bool:
    """Register the embedded Unicode faces on an FPDF instance.

    Returns True when every face loaded. A packaging gap (font files
    missing from the installation) logs a warning and leaves the core
    Latin-1 fonts in place - report generation then fails loudly on
    the first set_font call instead of silently losing Unicode text.
    """
    ok = True
    for family, style, fname in _UNICODE_FACES:
        path = FONT_DIR / fname
        try:
            pdf.add_font(family, style, str(path))
        except Exception as e:  # noqa: BLE001 - degrade with a visible reason
            logger.warning(
                "Unicode font %s could not be registered (%s) - falling "
                "back to the Latin-1 core font for that face",
                fname,
                e,
            )
            ok = False
    return ok


class PdfColors:
    """Red Hat brand colors for PDF reports."""

    RED = (204, 0, 0)  # Red Hat Red
    DARK_RED = (163, 0, 0)  # Darker red for headers
    BLACK = (21, 21, 21)  # Near black
    GRAY = (102, 102, 102)  # Medium gray
    LIGHT_GRAY = (240, 240, 240)  # Background gray
    WHITE = (255, 255, 255)
    GREEN = (63, 156, 53)  # Success green
    YELLOW = (236, 178, 0)  # Warning yellow
    ORANGE = (255, 140, 0)  # Incomplete/in-progress orange
    BLUE = (0, 102, 204)  # Link blue


class HealthCheckPDF(FPDF):
    """PDF Report Generator following Red Hat style guidelines"""

    def __init__(self, cluster_name: str = "Unknown", report_date: str = None):
        super().__init__()
        self.cluster_name = cluster_name
        self.report_date = report_date or datetime.now().strftime("%Y-%m-%d %H:%M")
        self.set_auto_page_break(auto=True, margin=20)
        # F17 (external audit 2026-12-16): every text run renders in the
        # embedded Unicode faces (see register_unicode_fonts)
        register_unicode_fonts(self)

    def header(self):
        """Page header with Red Hat styling"""
        # Check if cluster name is long (needs two-line header)
        show_cluster = (
            self.cluster_name
            and self.cluster_name != "Unknown"
            and self.cluster_name != "Unknown Cluster"
        )
        cluster_name_long = show_cluster and len(self.cluster_name) > 20

        # Red header bar (taller if two-line)
        header_height = 18 if cluster_name_long else 12
        self.set_fill_color(*PdfColors.RED)
        self.rect(0, 0, 210, header_height, "F")

        # Header text - first line
        self.set_font(FONT_SANS, "B", 10)
        self.set_text_color(*PdfColors.WHITE)
        self.set_xy(10, 3)
        self.cell(0, 6, "SAP HANA Cluster Health Check Report", align="L")

        # Cluster name in the middle (if short enough for one line)
        if show_cluster and not cluster_name_long:
            self.set_xy(70, 3)
            self.set_font(FONT_SANS, "B", 9)
            self.cell(70, 6, f"Cluster: {self.cluster_name}", align="C")

        # Date on the right
        self.set_xy(-60, 3)
        self.set_font(FONT_SANS, "", 8)
        self.cell(50, 6, self.report_date, align="R")

        # Second line for long cluster name
        if cluster_name_long:
            self.set_xy(10, 10)
            self.set_font(FONT_SANS, "B", 9)
            self.cell(0, 6, f"Cluster: {self.cluster_name}", align="C")

        self.ln(header_height + 3)

    def footer(self):
        """Page footer"""
        self.set_y(-15)
        self.set_font(FONT_SANS, "I", 8)
        self.set_text_color(*PdfColors.GRAY)
        self.cell(0, 10, f"Page {self.page_no()}/{{nb}}", align="C")

    def chapter_title(self, title: str):
        """Section header with Red Hat styling"""
        self.set_font(FONT_SANS, "B", 14)
        self.set_text_color(*PdfColors.DARK_RED)
        self.cell(0, 10, title, new_x="LMARGIN", new_y="NEXT")
        # Underline
        self.set_draw_color(*PdfColors.RED)
        self.set_line_width(0.5)
        self.line(10, self.get_y(), 200, self.get_y())
        self.ln(5)
        # Reset text color so subsequent content doesn't inherit heading color
        self.set_text_color(*PdfColors.BLACK)

    def sub_section(self, title: str):
        """Subsection header"""
        self.set_font(FONT_SANS, "B", 11)
        self.set_text_color(*PdfColors.BLACK)
        self.cell(0, 8, title, new_x="LMARGIN", new_y="NEXT")

    def body_text(self, text: str):
        """Regular body text"""
        self.set_font(FONT_SANS, "", 10)
        self.set_text_color(*PdfColors.BLACK)
        self.multi_cell(0, 5, text)
        self.ln(2)

    def status_badge(self, status: str, x: float = None, y: float = None):
        """Draw a colored status badge"""
        if x is not None:
            self.set_x(x)
        if y is not None:
            self.set_y(y)

        colors = {
            "PASSED": PdfColors.GREEN,
            "FAILED": PdfColors.RED,
            "WARNING": PdfColors.YELLOW,
            "SKIPPED": PdfColors.GRAY,
            "ERROR": PdfColors.RED,
            "CRITICAL": PdfColors.RED,
            "CRITICAL - INCOMPLETE": PdfColors.RED,
            "FAILED - INCOMPLETE": PdfColors.ORANGE,
            "NEEDS ATTENTION": PdfColors.YELLOW,
            "HEALTHY": PdfColors.GREEN,
        }

        color = colors.get(status.upper(), PdfColors.GRAY)

        self.set_fill_color(*color)
        self.set_text_color(*PdfColors.WHITE)
        self.set_font(FONT_SANS, "B", 8)

        width = self.get_string_width(status) + 6
        self.cell(width, 6, status, fill=True, align="C")
        self.set_text_color(*PdfColors.BLACK)

    def info_table(self, data: Dict[str, str]):
        """Draw an info table with key-value pairs"""
        self.set_font(FONT_SANS, "", 10)
        col_width = 50

        for key, value in data.items():
            self.set_font(FONT_SANS, "B", 10)
            self.set_text_color(*PdfColors.GRAY)
            self.cell(col_width, 7, f"{key}:", align="L")

            self.set_font(FONT_SANS, "", 10)
            self.set_text_color(*PdfColors.BLACK)
            self.cell(0, 7, str(value), new_x="LMARGIN", new_y="NEXT")

    def check_result_row(
        self,
        check_id: str,
        description: str,
        status: str,
        message: str = "",
        node: str = "",
    ):
        """Draw a check result row"""
        # Estimate row height to avoid orphaned badges across page breaks:
        # badge+check_id (6) + description (5) + message (4) + spacing (2) = ~17mm min
        row_height = 17
        if message:
            # Estimate extra height for long wrapped messages
            row_height += 4 * max(1, len(message) // 80)
        if self.get_y() + row_height > self.h - self.b_margin:
            self.add_page()

        # Background for alternating rows
        y_start = self.get_y()

        # Status badge
        self.status_badge(status)
        self.set_xy(30, y_start)

        # Check ID
        self.set_font(FONT_SANS, "B", 9)
        self.set_text_color(*PdfColors.BLACK)
        self.cell(0, 6, check_id, new_x="LMARGIN", new_y="NEXT")

        # Description (on separate line, indented)
        self.set_x(30)
        self.set_font(FONT_SANS, "", 8)
        self.set_text_color(*PdfColors.GRAY)
        self.multi_cell(170, 4, description)

        # Message and node if present
        if message or node:
            self.set_x(30)
            self.set_font(FONT_SANS, "I", 8)
            self.set_text_color(*PdfColors.GRAY)
            prefix = f"Node: {node} | " if node else ""
            if message:
                # Show full message with word-wrap (multi_cell handles line breaks)
                self.multi_cell(170, 4, prefix + message)
            else:
                label = prefix[:-3] if prefix.endswith(" | ") else prefix
                self.cell(0, 5, label, new_x="LMARGIN", new_y="NEXT")

        self.ln(2)

    def command_block(self, command: str, description: str = ""):
        """Draw a command block (code style)"""
        if description:
            self.set_font(FONT_SANS, "I", 9)
            self.set_text_color(*PdfColors.GRAY)
            self.cell(0, 5, f"# {description}", new_x="LMARGIN", new_y="NEXT")

        # Command background
        self.set_fill_color(*PdfColors.LIGHT_GRAY)
        self.set_font(FONT_MONO, "", 9)
        self.set_text_color(*PdfColors.BLACK)

        # Handle multi-line commands
        lines = command.split("\n")
        for line in lines:
            self.cell(0, 6, f"  {line}", fill=True, new_x="LMARGIN", new_y="NEXT")
        self.ln(3)

    def recommendation_box(
        self, priority: str, title: str, description: str, commands: List[str] = None
    ):
        """Draw a recommendation box"""
        y_start = self.get_y()

        # Priority indicator
        priority_colors = {
            "1": PdfColors.RED,
            "2": PdfColors.YELLOW,
            "3": PdfColors.BLUE,
        }
        color = priority_colors.get(priority, PdfColors.GRAY)

        # Left border
        self.set_draw_color(*color)
        self.set_line_width(2)
        self.line(10, y_start, 10, y_start + 20)

        # Title
        self.set_x(15)
        self.set_font(FONT_SANS, "B", 10)
        self.set_text_color(*PdfColors.BLACK)
        self.cell(0, 6, f"Priority {priority}: {title}", new_x="LMARGIN", new_y="NEXT")

        # Description
        self.set_x(15)
        self.set_font(FONT_SANS, "", 9)
        self.set_text_color(*PdfColors.GRAY)
        self.multi_cell(180, 5, description)

        # Commands
        if commands:
            self.ln(2)
            for cmd in commands:
                self.set_x(15)
                self.command_block(cmd)

        self.ln(5)
