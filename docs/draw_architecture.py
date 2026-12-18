#!/usr/bin/env python3
"""Architecture diagram of sap-cluster-checks (health check flow).

Draws the block diagram with PIL and writes it as a JPEG next to this
script, in German and/or English:

    python3 docs/draw_architecture.py          # both languages
    python3 docs/draw_architecture.py de       # German only
    python3 docs/draw_architecture.py en       # English only

    → docs/architecture_healthcheck_de.jpg  (2700 x 2980)
    → docs/architecture_healthcheck_en.jpg  (2700 x 2980)

Fonts come from the shipped package (sap_cluster_checks/report/fonts)
with a system-font fallback, so the script runs on a plain checkout
with Pillow installed. Requires: python3 -m pip install Pillow.

Geometry is pre-calculated: every box height covers its rendered
content (title + sublines + mono block) plus margin; all coordinates
were checked against overlaps and canvas bounds.
"""

import math
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

W, H = 2700, 2980
CX = W // 2
BG = (252, 252, 250)
FG = (24, 24, 24)
RED = (204, 0, 0)  # main flow (Red Hat red, darkened)
BLUE = (0, 102, 153)  # data artifacts (YAML/PDF)
GREEN = (40, 130, 70)  # declarative inputs & verification

_REPO_FONTS = Path(__file__).resolve().parents[1] / "sap_cluster_checks" / "report" / "fonts"
_SYS_FONTS = Path("/usr/share/fonts")


def _find_font(basename):
    """Shipped package fonts first, then a system search (Fedora/RHEL layout)."""
    candidates = [
        _REPO_FONTS / basename,
        _SYS_FONTS / "dejavu-sans-fonts" / basename,
        _SYS_FONTS / "liberation-mono-fonts" / basename,
    ]
    for c in candidates:
        if c.is_file():
            return str(c)
    raise FileNotFoundError(f"font not found: {basename} (searched {candidates})")


# ============================ Text strings ============================
# All labels of the diagram, per language. Technical identifiers
# (module names, file names, CheckResult fields) stay English in both.

STRINGS = {
    "de": {
        "title": "sap-cluster-checks — Architektur des Health Checks",
        "subtitle": "Live- und SOSreport-Analyse · read-only · regelbasiert "
        "(Stand v3.13.0, 2026-12-18)",
        "live": ("LIVE-CLUSTER", ["SSH · lokal · Ansible"]),
        "sos": ("SOSREPORT-ARCHIV", ["Offline-Auswertung"]),
        "step1": (
            "STEP 1 · ACCESS DISCOVERY",
            [
                "Erreichbarkeit, Cluster-Mitgliedschaft, Zugriffsart je Node",
                "→ schreibt cluster_access_config.yaml",
            ],
        ),
        "orch": (
            "ORCHESTRIERUNG — STEPS 2–4",
            [
                "2 Cluster-Konfiguration · 3 Pacemaker/Corosync · 4 SAP-spezifisch",
                "sequenzielle Phasen · parallele Checks · Gates · Topologie-Filter",
            ],
        ),
        "dispatch_lbl": "wann / wo ein Check läuft",
        "engine": (
            "RULES ENGINE",
            [
                "Loader (Schema-Guard v3.12+) → Ausführung → Scope-Aggregation",
                "13 Operatoren · custom_check-Registry · fail-closed",
            ],
        ),
        "rules_lbl": "was geprüft wird (31 Regeln)",
        "checkresult_lbl": "CheckResult je Node/Cluster",
        "checkresult": ("CheckResult — die eine Ergebnisstruktur", []),
        "step5": (
            "STEP 5 · REPORT — schreibt das Analyse-YAML",
            ["ein Timestamp für Dateiname + Daten · Secrets redigiert"],
        ),
        "console": (
            "KONSOLE & EXIT-CODE",
            [
                "Summary aus derselben Zählung wie der Report",
                "--cron: Drift-Report gegen den letzten Lauf",
            ],
        ),
        "pdf": (
            "PDF-REPORT",
            ["rendert NUR aus dem Analyse-YAML", "generische Empfehlungsbox je FAILED-Check"],
        ),
        "yaml_lbl": "Analyse-YAML · single source of truth",
        "ci_title": "REPO-TEST-SUITE (CI) — verifiziert das Werkzeug, nicht den Cluster",
        "ci_lines": [
            "Acceptance-Harness: führt die acceptance-Fälle JEDER Regel durch "
            "die echte Engine (parametrisiert)",
            "Schema-Tests · Docs-Consistency · Dispatch-Validierung · "
            "ssh_replay-Corpora (SAP_HC_RECORD)",
            "1985 Tests — jeder Acceptance-Fall im Regel-YAML ist automatisch ein Suite-Test",
        ],
        "acceptance_lbl": "acceptance-Fälle",
        "footer": "Review-Artifact 2026-12-18 · generiert von docs/draw_architecture.py",
    },
    "en": {
        "title": "sap-cluster-checks — Health Check Architecture",
        "subtitle": "Live and SOSreport analysis · read-only · rule-based "
        "(as of v3.13.0, 2026-12-18)",
        "live": ("LIVE CLUSTER", ["SSH · local · Ansible"]),
        "sos": ("SOSREPORT ARCHIVE", ["Offline analysis"]),
        "step1": (
            "STEP 1 · ACCESS DISCOVERY",
            [
                "Reachability, cluster membership, access method per node",
                "→ writes cluster_access_config.yaml",
            ],
        ),
        "orch": (
            "ORCHESTRATION — STEPS 2–4",
            [
                "2 Cluster configuration · 3 Pacemaker/Corosync · 4 SAP-specific",
                "sequential phases · parallel checks · gates · topology filters",
            ],
        ),
        "dispatch_lbl": "when / where a check runs",
        "engine": (
            "RULES ENGINE",
            [
                "Loader (schema guard v3.12+) → execution → scope aggregation",
                "13 operators · custom_check registry · fail-closed",
            ],
        ),
        "rules_lbl": "what is checked (31 rules)",
        "checkresult_lbl": "CheckResult per node/cluster",
        "checkresult": ("CheckResult — the one result structure", []),
        "step5": (
            "STEP 5 · REPORT — writes the analysis YAML",
            ["one timestamp for filename + data · secrets redacted"],
        ),
        "console": (
            "CONSOLE & EXIT CODE",
            [
                "Summary from the same count as the report",
                "--cron: drift report against the last run",
            ],
        ),
        "pdf": (
            "PDF REPORT",
            ["renders ONLY from the analysis YAML", "generic recommendation box per FAILED check"],
        ),
        "yaml_lbl": "Analysis YAML · single source of truth",
        "ci_title": "REPO TEST SUITE (CI) — verifies the tool, not the cluster",
        "ci_lines": [
            "Acceptance harness: runs EVERY rule's acceptance cases through "
            "the real engine (parametrized)",
            "Schema tests · docs consistency · dispatch validation · "
            "ssh_replay corpora (SAP_HC_RECORD)",
            "1985 tests — every acceptance case in a rule YAML is automatically a suite test",
        ],
        "acceptance_lbl": "acceptance cases",
        "footer": "Review artifact 2026-12-18 · generated by docs/draw_architecture.py",
    },
}


def draw(lang: str) -> Path:
    """Render the diagram for one language; returns the output path."""
    s = STRINGS[lang]
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)

    F_TITLE = ImageFont.truetype(_find_font("DejaVuSans-Bold.ttf"), 60)
    F_BOX = ImageFont.truetype(_find_font("DejaVuSans-Bold.ttf"), 36)
    F_SUB = ImageFont.truetype(_find_font("DejaVuSans.ttf"), 29)
    F_SMALL = ImageFont.truetype(_find_font("DejaVuSans.ttf"), 25)
    F_ARROW = ImageFont.truetype(_find_font("DejaVuSans-Bold.ttf"), 27)
    F_MONO = ImageFont.truetype(_find_font("LiberationMono-Regular.ttf"), 26)

    def tw(fnt, text):
        return d.textlength(text, font=fnt)

    def box(x, y, w, h, title, lines, border, mono_lines=None, fill=(255, 255, 255)):
        d.rounded_rectangle([x, y, x + w, y + h], radius=18, fill=fill, outline=border, width=4)
        cx = x + w // 2
        ty = y + 18
        d.text((cx - tw(F_BOX, title) / 2, ty), title, font=F_BOX, fill=FG)
        ty += F_BOX.size + 12
        for line in lines:
            d.text((cx - tw(F_SUB, line) / 2, ty), line, font=F_SUB, fill=(60, 60, 60))
            ty += F_SUB.size + 7
        if mono_lines:
            ty += 8
            mw = max(tw(F_MONO, m) for m in mono_lines)
            pad = 22
            bh = (F_MONO.size + 9) * len(mono_lines) + 14
            d.rounded_rectangle(
                [cx - mw / 2 - pad, ty, cx + mw / 2 + pad, ty + bh],
                radius=10,
                fill=(245, 246, 248),
                outline=(212, 212, 216),
                width=2,
            )
            ty += 7
            for m in mono_lines:
                d.text((cx - mw / 2, ty), m, font=F_MONO, fill=(70, 70, 90))
                ty += F_MONO.size + 9

    def arrow(x1, y1, x2, y2, color=RED, width=6):
        d.line([x1, y1, x2, y2], fill=color, width=width)
        ang = math.atan2(y2 - y1, x2 - x1)
        L, A = 24, 0.45
        for sign in (+1, -1):
            d.line(
                [x2, y2, x2 - L * math.cos(ang - sign * A), y2 - L * math.sin(ang - sign * A)],
                fill=color,
                width=width,
            )

    def harrow(x1, y, x2, color=GREEN, width=5):
        arrow(x1, y, x2, y, color, width)

    def dashed_v(x, y1, y2, color=GREEN):
        n = max(2, int((y2 - y1) // 30))
        for i in range(n):
            t1, t2 = i / n, (i + 0.55) / n
            d.line([x, y1 + (y2 - y1) * t1, x, y1 + (y2 - y1) * t2], fill=color, width=5)
        d.polygon([(x - 12, y2 - 20), (x + 12, y2 - 20), (x, y2)], fill=color)

    # ============================= Title =============================
    d.text(((W - tw(F_TITLE, s["title"])) / 2, 48), s["title"], font=F_TITLE, fill=FG)
    d.text(
        ((W - tw(F_SUB, s["subtitle"])) / 2, 132), s["subtitle"], font=F_SUB, fill=(120, 120, 120)
    )

    # ===================== Umgebung / Environment ====================
    Y0, BW, BH = 220, 840, 130
    t, lines = s["live"]
    box(CX - BW - 40, Y0, BW, BH, t, lines, BLUE)
    t, lines = s["sos"]
    box(CX + 40, Y0, BW, BH, t, lines, BLUE)

    # ===================== Step 1: Access Discovery ==================
    Y1, H1 = 480, 220
    arrow(CX - BW / 2 - 40, Y0 + BH, CX - 60, Y1 - 4)
    arrow(CX + BW / 2 + 40, Y0 + BH, CX + 60, Y1 - 4)
    t, lines = s["step1"]
    box(
        CX - 700,
        Y1,
        1400,
        H1,
        t,
        lines,
        RED,
        mono_lines=["access/ssh_discovery.py · sosreport_discovery.py · discover_access.py"],
    )

    # ===================== Orchestrierung / Orchestration ============
    Y2, H2 = 820, 220
    arrow(CX, Y1 + H1, CX, Y2 - 4)
    t, lines = s["orch"]
    box(
        CX - 700,
        Y2,
        1400,
        H2,
        t,
        lines,
        RED,
        mono_lines=["cli.py (GateRegistry) · lib/steps.py · lib/phase_hooks.py"],
    )

    # dispatch manifest (right)
    RX, RW = 2160, 500
    d.text(
        (RX + RW / 2 - tw(F_SMALL, s["dispatch_lbl"]) / 2, Y2 - 100),
        s["dispatch_lbl"],
        font=F_SMALL,
        fill=GREEN,
    )
    box(
        RX,
        Y2 - 60,
        RW,
        250,
        "check_dispatch.yaml",
        [],
        GREEN,
        mono_lines=["steps → phases", "gate: hana_installed", "topology: [Scale-Out]"],
    )
    harrow(RX, Y2 + 40, CX + 706, width=5)

    # ===================== Rules Engine ==============================
    Y3, H3 = 1160, 250
    arrow(CX, Y2 + H2, CX, Y3 - 4)
    t, lines = s["engine"]
    box(
        CX - 700,
        Y3,
        1400,
        H3,
        t,
        lines,
        RED,
        mono_lines=[
            "rules/loader.py · execution.py · scopes.py",
            "rules/operators.py · rules/handlers/",
        ],
    )

    # rule yamls (right)
    RY, RH = Y3 - 30, 310
    d.text(
        (RX + RW / 2 - tw(F_SMALL, s["rules_lbl"]) / 2, RY - 40),
        s["rules_lbl"],
        font=F_SMALL,
        fill=GREEN,
    )
    box(
        RX,
        RY,
        RW,
        RH,
        "CHK_*.yaml",
        [],
        GREEN,
        mono_lines=[
            "source_definitions",
            "→ parser (regex)",
            "→ validation_logic",
            "acceptance: Fälle" if lang == "de" else "acceptance: cases",
            "remediation: Fix-Hint",
        ],
    )
    harrow(RX, Y3 + 80, CX + 706, width=5)

    # ===================== CheckResult ===============================
    Y4, H4 = 1530, 180
    arrow(CX, Y3 + H3, CX, Y4 - 4)
    d.text((CX + 16, Y3 + H3 + 16), s["checkresult_lbl"], font=F_ARROW, fill=RED)
    t, lines = s["checkresult"]
    box(
        CX - 700,
        Y4,
        1400,
        H4,
        t,
        lines,
        BLUE,
        mono_lines=[
            "check_id · node · status · severity · message",
            "description · remediation · details{parsed, failed}",
        ],
    )

    # ===================== Step 5: Report ============================
    Y5, H5 = 1830, 215
    arrow(CX, Y4 + H4, CX, Y5 - 4)
    t, lines = s["step5"]
    box(
        CX - 700,
        Y5,
        1400,
        H5,
        t,
        lines,
        RED,
        mono_lines=["lib/step_report.py · lib/run_summary.py", "{ts}_{cluster}_hc_{hash8}.yaml"],
    )

    # ===================== Outputs ===================================
    Y6, H6 = 2170, 220
    OW = 740
    arrow(CX - 420, Y5 + H5, CX - 420, Y6 - 4, BLUE)
    arrow(CX + 420, Y5 + H5, CX + 420, Y6 - 4, BLUE)
    t, lines = s["console"]
    box(CX - OW - 90, Y6, OW, H6, t, lines, BLUE, mono_lines=["lib/drift_report.py"])
    t, lines = s["pdf"]
    box(
        CX + 90, Y6, OW, H6, t, lines, BLUE, mono_lines=["report_generator.py · report/sections.py"]
    )
    d.text(
        (CX - tw(F_ARROW, s["yaml_lbl"]) / 2, Y5 + H5 + 16), s["yaml_lbl"], font=F_ARROW, fill=BLUE
    )

    # ===================== Repo-Test-Suite (bottom) ===================
    Y7, H7 = 2530, 240
    PX, PW2 = 240, 2420
    d.rounded_rectangle(
        [PX, Y7, PX + PW2, Y7 + H7], radius=18, fill=(240, 248, 243), outline=GREEN, width=4
    )
    d.text(
        (CX - tw(F_BOX, s["ci_title"]) / 2, Y7 + 18), s["ci_title"], font=F_BOX, fill=(30, 90, 55)
    )
    ty = Y7 + 74
    for line in s["ci_lines"]:
        d.text((CX - tw(F_SMALL, line) / 2, ty), line, font=F_SMALL, fill=(60, 90, 72))
        ty += F_SMALL.size + 11

    # dashed: acceptance cases flow into the CI harness
    dashed_v(RX + RW / 2, RY + RH, Y7, GREEN)
    d.text(
        (RX + RW / 2 + 16, (RY + RH + Y7) / 2 - 14), s["acceptance_lbl"], font=F_SMALL, fill=GREEN
    )

    # footer
    d.text(
        ((W - tw(F_SMALL, s["footer"])) / 2, H - 70),
        s["footer"],
        font=F_SMALL,
        fill=(150, 150, 150),
    )

    out = Path(__file__).resolve().parent / f"architecture_healthcheck_{lang}.jpg"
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
