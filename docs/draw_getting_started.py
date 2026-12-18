#!/usr/bin/env python3
"""Getting-started cheat sheet for sap-hc (health check tool).

Draws the essential invocations with PIL: inputs (hosts / sosreports /
local node) on the left, sap-hc in the center, outputs (PDF, analysis
YAML, console + exit code) on the right, plus an installation strip and
a grid of further essential calls.

    python3 docs/draw_getting_started.py          # both languages
    python3 docs/draw_getting_started.py de       # German only
    python3 docs/draw_getting_started.py en       # English only

    → docs/getting_started_de.jpg  (2700 x 1950)
    → docs/getting_started_en.jpg  (2700 x 1950)

Fonts come from the shipped package (sap_cluster_checks/report/fonts)
with a system-font fallback; requires Pillow
(python3 -m pip install Pillow). Geometry pre-calculated; verified
via pixel probes.
"""

import math
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

W, H = 2700, 1950
CX = W // 2
BG = (252, 252, 250)
FG = (24, 24, 24)
RED = (204, 0, 0)  # the sap-hc center box (Red Hat red)
BLUE = (0, 102, 153)  # outputs
GREEN = (40, 130, 70)  # inputs

_REPO_FONTS = Path(__file__).resolve().parents[1] / "sap_cluster_checks" / "report" / "fonts"
_SYS_FONTS = Path("/usr/share/fonts")


def _find_font(basename):
    candidates = [
        _REPO_FONTS / basename,
        _SYS_FONTS / "dejavu-sans-fonts" / basename,
        _SYS_FONTS / "liberation-mono-fonts" / basename,
    ]
    for c in candidates:
        if c.is_file():
            return str(c)
    raise FileNotFoundError(f"font not found: {basename}")


STRINGS = {
    "de": {
        "title": "sap-hc — Erste Schritte (Getting Started)",
        "subtitle": "Der komplette Health Check mit einem Aufruf · read-only · live oder offline",
        "install_lbl": "INSTALLATION (einmalig)",
        "install": [
            'pipx install "sap-cluster-checks[pdf] @ '
            'git+https://github.com/mmoster/tool.sap_cluster_checks.git"',
            "Release-Wheel: .../releases/download/v3.13.0/"
            "sap_cluster_checks-3.13.0-py3-none-any.whl",
        ],
        "hosts": ("HOSTS", ["hana-01 hana-02"]),
        "sos": ("SOSREPORTS", ["-s /sosreport-dir"]),
        "local": ("LOKALER NODE", ["--local"]),
        "center_title": "sap-hc",
        "center_sub": [
            "read-only · 5 Schritte · 31 Checks",
            "Live-Prüfung (SSH/Ansible) oder SOSreport-Analyse",
        ],
        "center_mono": ["sap-hc hana-01 hana-02"],
        "pdf": (
            "PDF-REPORT",
            ["das Untersuchungsergebnis als PDF"],
            ["{ts}_health_check_report_", "{cluster}_{hhmm}_hc_{hash8}.pdf"],
        ),
        "yaml": ("ANALYSE-YAML", ["Basis für den Re-Render"], ["{ts}_{cluster}_hc_{hash8}.yaml"]),
        "console": (
            "KONSOLE & EXIT-CODE",
            ["Summary + Gesamturteil"],
            ["0 = healthy", "1 = Findings", "2 = Installation nötig"],
        ),
        "more_title": "WEITERE WICHTIGE AUFRUFE",
        "more": [
            ("sap-hc --local", "Prüfung direkt auf dem Cluster-Node"),
            ("sap-hc --cron --no-pdf <hosts>", "geplant per crontab · Drift-Report"),
            ("sap-hc --describe [CHK_X]", "Doku im Tool: alle Checks oder einen im Detail"),
            ("sap-hc --list-rules", "alle 31 Checks mit Severity auflisten"),
            ("sap-hc --report <analyse.yaml>", "PDF offline aus dem Analyse-YAML neu rendern"),
            ("sap-hc --try-rule <regel.yaml>", "Regel offline gegen ihre Acceptance-Fälle prüfen"),
            ("sap-hc --suggest", "Vorschläge zur Behebung aus dem letzten Lauf"),
            ("sap-hc --update", "Upgrade auf das neueste signierte Release"),
        ],
        "footer": "Review-Artifact 2026-12-18 · generiert von docs/draw_getting_started.py · "
        "Details: sap-hc --describe",
    },
    "en": {
        "title": "sap-hc — Getting Started",
        "subtitle": "The complete health check in one call · read-only · live or offline",
        "install_lbl": "INSTALLATION (once)",
        "install": [
            'pipx install "sap-cluster-checks[pdf] @ '
            'git+https://github.com/mmoster/tool.sap_cluster_checks.git"',
            "Release wheel: .../releases/download/v3.13.0/"
            "sap_cluster_checks-3.13.0-py3-none-any.whl",
        ],
        "hosts": ("HOSTS", ["hana-01 hana-02"]),
        "sos": ("SOSREPORTS", ["-s /sosreport-dir"]),
        "local": ("LOCAL NODE", ["--local"]),
        "center_title": "sap-hc",
        "center_sub": [
            "read-only · 5 steps · 31 checks",
            "live check (SSH/Ansible) or SOSreport analysis",
        ],
        "center_mono": ["sap-hc hana-01 hana-02"],
        "pdf": (
            "PDF REPORT",
            ["the examination result as PDF"],
            ["{ts}_health_check_report_", "{cluster}_{hhmm}_hc_{hash8}.pdf"],
        ),
        "yaml": ("ANALYSIS YAML", ["basis for re-rendering"], ["{ts}_{cluster}_hc_{hash8}.yaml"]),
        "console": (
            "CONSOLE & EXIT CODE",
            ["summary + overall verdict"],
            ["0 = healthy", "1 = findings", "2 = installation needed"],
        ),
        "more_title": "MORE ESSENTIAL CALLS",
        "more": [
            ("sap-hc --local", "run directly on the cluster node"),
            ("sap-hc --cron --no-pdf <hosts>", "scheduled via crontab · drift report"),
            ("sap-hc --describe [CHK_X]", "in-tool docs: all checks or one in detail"),
            ("sap-hc --list-rules", "list all 31 checks with severity"),
            ("sap-hc --report <analysis.yaml>", "re-render the PDF offline from the analysis YAML"),
            ("sap-hc --try-rule <rule.yaml>", "test a rule offline against its acceptance cases"),
            ("sap-hc --suggest", "remediation suggestions from the last run"),
            ("sap-hc --update", "upgrade to the newest signed release"),
        ],
        "footer": "Review artifact 2026-12-18 · generated by docs/draw_getting_started.py · "
        "details: sap-hc --describe",
    },
}


def draw(lang: str) -> Path:
    s = STRINGS[lang]
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)

    F_TITLE = ImageFont.truetype(_find_font("DejaVuSans-Bold.ttf"), 58)
    F_BOX = ImageFont.truetype(_find_font("DejaVuSans-Bold.ttf"), 34)
    F_CENTER = ImageFont.truetype(_find_font("DejaVuSans-Bold.ttf"), 64)
    F_SUB = ImageFont.truetype(_find_font("DejaVuSans.ttf"), 28)
    F_SMALL = ImageFont.truetype(_find_font("DejaVuSans.ttf"), 25)
    F_MONO = ImageFont.truetype(_find_font("LiberationMono-Regular.ttf"), 26)

    def tw(fnt, text):
        return d.textlength(text, font=fnt)

    def box(x, y, w, h, title, subs, border, mono_lines=None, fill=(255, 255, 255)):
        d.rounded_rectangle([x, y, x + w, y + h], radius=16, fill=fill, outline=border, width=4)
        cx = x + w // 2
        ty = y + 16
        d.text((cx - tw(F_BOX, title) / 2, ty), title, font=F_BOX, fill=FG)
        ty += F_BOX.size + 11
        for line in subs:
            d.text((cx - tw(F_SUB, line) / 2, ty), line, font=F_SUB, fill=(60, 60, 60))
            ty += F_SUB.size + 6
        if mono_lines:
            ty += 6
            mw = max(tw(F_MONO, m) for m in mono_lines)
            pad = 18
            bh = (F_MONO.size + 8) * len(mono_lines) + 12
            d.rounded_rectangle(
                [cx - mw / 2 - pad, ty, cx + mw / 2 + pad, ty + bh],
                radius=10,
                fill=(245, 246, 248),
                outline=(212, 212, 216),
                width=2,
            )
            ty += 6
            for m in mono_lines:
                d.text((cx - mw / 2, ty), m, font=F_MONO, fill=(70, 70, 90))
                ty += F_MONO.size + 8

    def arrow(x1, y1, x2, y2, color, width=6, head=22):
        d.line([x1, y1, x2, y2], fill=color, width=width)
        ang = math.atan2(y2 - y1, x2 - x1)
        L, A = head, 0.45
        for sign in (+1, -1):
            d.line(
                [x2, y2, x2 - L * math.cos(ang - sign * A), y2 - L * math.sin(ang - sign * A)],
                fill=color,
                width=width,
            )

    # ============================ Title ============================
    d.text(((W - tw(F_TITLE, s["title"])) / 2, 40), s["title"], font=F_TITLE, fill=FG)
    d.text(
        ((W - tw(F_SUB, s["subtitle"])) / 2, 116), s["subtitle"], font=F_SUB, fill=(120, 120, 120)
    )

    # ======================== Install strip ========================
    IX, IY, IW, IH = 240, 170, 2420, 130
    d.rounded_rectangle(
        [IX, IY, IX + IW, IY + IH], radius=16, fill=(240, 248, 243), outline=GREEN, width=4
    )
    d.text((IX + 28, IY + 16), s["install_lbl"], font=F_BOX, fill=(30, 90, 55))
    ty = IY + 64
    for line in s["install"]:
        d.text((IX + 28, ty), line, font=F_MONO, fill=(60, 90, 72))
        ty += F_MONO.size + 10

    # ========================= Main flow ===========================
    LX, LW = 240, 560
    CTX, CTW = 1040, 720
    RX, RW = 1980, 580

    left_boxes = [s["hosts"], s["sos"], s["local"]]
    lys = [450, 660, 870]
    for (title, mono), ly in zip(left_boxes, lys):
        box(LX, ly, LW, 150, title, [], GREEN, mono_lines=mono)

    # center box (the hero)
    CY, CH = 460, 570
    d.rounded_rectangle(
        [CTX, CY, CTX + CTW, CY + CH], radius=20, fill=(255, 255, 255), outline=RED, width=6
    )
    ccx = CTX + CTW // 2
    d.text(
        (ccx - tw(F_CENTER, s["center_title"]) / 2, CY + 150),
        s["center_title"],
        font=F_CENTER,
        fill=RED,
    )
    ty = CY + 150 + F_CENTER.size + 26
    for line in s["center_sub"]:
        d.text((ccx - tw(F_SUB, line) / 2, ty), line, font=F_SUB, fill=(60, 60, 60))
        ty += F_SUB.size + 8
    mw = max(tw(F_MONO, m) for m in s["center_mono"])
    by = ty + 16
    d.rounded_rectangle(
        [
            ccx - mw / 2 - 24,
            by,
            ccx + mw / 2 + 24,
            by + (F_MONO.size + 8) * len(s["center_mono"]) + 12,
        ],
        radius=10,
        fill=(255, 246, 246),
        outline=RED,
        width=2,
    )
    for m in s["center_mono"]:
        d.text((ccx - mw / 2, by + 6), m, font=F_MONO, fill=(120, 20, 20))
        by += F_MONO.size + 8

    # right boxes
    pdf_t, pdf_s, pdf_m = s["pdf"]
    box(RX, 430, RW, 225, pdf_t, pdf_s, BLUE, mono_lines=pdf_m)
    yaml_t, yaml_s, yaml_m = s["yaml"]
    box(RX, 685, RW, 190, yaml_t, yaml_s, BLUE, mono_lines=yaml_m)
    con_t, con_s, con_m = s["console"]
    box(RX, 905, RW, 260, con_t, con_s, BLUE, mono_lines=con_m)

    # arrows in (green)
    for ly in lys:
        arrow(LX + LW + 4, ly + 75, CTX - 6, ly + 75, GREEN, width=5, head=18)
    # arrows out (blue; the PDF arrow is thick - the user-facing result)
    arrow(CTX + CTW + 6, 542, RX - 8, 542, BLUE, width=9, head=26)
    arrow(CTX + CTW + 6, 780, RX - 8, 780, BLUE, width=5, head=18)
    arrow(CTX + CTW + 6, 990, RX - 8, 1035, BLUE, width=5, head=18)

    # ===================== More essential calls ====================
    MY = 1240
    d.rounded_rectangle(
        [240, MY, 2460, MY + 470], radius=16, fill=(255, 255, 255), outline=(180, 180, 184), width=3
    )
    d.text((CX - tw(F_BOX, s["more_title"]) / 2, MY + 16), s["more_title"], font=F_BOX, fill=FG)
    col_x = [300, 1400]
    row_y = [MY + 78, MY + 178, MY + 278, MY + 378]
    for i, (cmd, desc) in enumerate(s["more"]):
        x = col_x[i % 2]
        y = row_y[i // 2]
        d.text((x, y), cmd, font=F_MONO, fill=(120, 20, 20))
        d.text((x, y + 36), desc, font=F_SMALL, fill=(60, 60, 60))

    # footer
    d.text(
        ((W - tw(F_SMALL, s["footer"])) / 2, H - 60),
        s["footer"],
        font=F_SMALL,
        fill=(150, 150, 150),
    )

    out = Path(__file__).resolve().parent / f"getting_started_{lang}.jpg"
    img.save(out, "JPEG", quality=92)
    print("written:", out, img.size)
    return out


def main(argv):
    langs = argv[1:] or ["de", "en"]
    for lang in langs:
        if lang not in STRINGS:
            raise SystemExit(f"unknown language {lang!r} (supported: {', '.join(STRINGS)})")
        draw(lang)


if __name__ == "__main__":
    main(sys.argv)
