"""PDF report (reportlab): title, request, summary, insights, chart, table, verification,
SQL appendix and provenance. Deterministic: the same package gives the same content."""
from __future__ import annotations

import textwrap
from pathlib import Path
from typing import TYPE_CHECKING

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import (
    Image,
    KeepTogether,
    ListFlowable,
    ListItem,
    PageBreak,
    Paragraph,
    Preformatted,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)
from xml.sax.saxutils import escape

from .dataset import fmt_cell

if TYPE_CHECKING:
    from .exports import ReportPackage

ACCENT = colors.HexColor("#2a6fdb")
MUTED = colors.HexColor("#5f6670")


def _styles() -> dict[str, ParagraphStyle]:
    base = getSampleStyleSheet()
    return {
        "title": ParagraphStyle("t", parent=base["Title"], alignment=TA_LEFT, fontSize=18, spaceAfter=4),
        "meta": ParagraphStyle("m", parent=base["Normal"], fontSize=8, textColor=MUTED, spaceAfter=10),
        "h2": ParagraphStyle("h", parent=base["Heading2"], fontSize=12, textColor=ACCENT, spaceBefore=10, spaceAfter=4),
        "body": ParagraphStyle("b", parent=base["Normal"], fontSize=9.5, leading=13),
        "small": ParagraphStyle("s", parent=base["Normal"], fontSize=7.5, leading=9.5),
        "code": ParagraphStyle("c", parent=base["Code"], fontSize=7.5, leading=9.5),
    }


def _p(text: str, style: ParagraphStyle) -> Paragraph:
    return Paragraph(escape(str(text)).replace("\n", "<br/>"), style)


def _table(rows: list[list], widths=None, header: bool = True) -> Table:
    table = Table(rows, colWidths=widths, repeatRows=1 if header else 0)
    style = [
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#d0d4da")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("FONTSIZE", (0, 0), (-1, -1), 7.5),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ]
    if header:
        style += [("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef2f8")), ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold")]
    table.setStyle(TableStyle(style))
    return table


def build_pdf(package: "ReportPackage", path: Path, *, table_rows: int = 50) -> Path:
    s = _styles()
    spec = package.spec
    doc = SimpleDocTemplate(str(path), pagesize=A4, leftMargin=1.8 * cm, rightMargin=1.8 * cm,
                            topMargin=1.6 * cm, bottomMargin=1.6 * cm, title=spec.title,
                            author="ReportBox", subject=package.request_id)
    width = A4[0] - 3.6 * cm
    story: list = [
        _p(spec.title, s["title"]),
        _p(f"{package.app_name} | request {package.request_id} | generated {package.generated_at:%Y-%m-%d %H:%M} UTC "
           + (f"| frozen report {package.report_ref}, invariants passed" if package.report_ref
              else "| verified and approved"), s["meta"]),
        _p("About this report" if package.report_ref else "Request", s["h2"]), _p(package.request_text, s["body"]),
    ]
    if package.parameters:
        from .narrative import params_text

        story += [_p("Parameters for this run", s["h2"]), _p(params_text(package.parameters), s["body"])]
    story += [_p("Summary", s["h2"]), _p(spec.summary, s["body"])]
    if spec.insights:
        story.append(_p("Key insights", s["h2"]))
        story.append(ListFlowable([ListItem(_p(i.text, s["body"]), leftIndent=10) for i in spec.insights],
                                  bulletType="bullet", start="•", leftIndent=10))
    for chart_path in [package.chart_path, *package.extra_chart_paths]:
        if chart_path and Path(chart_path).exists():
            image = Image(str(chart_path))
            ratio = image.imageHeight / image.imageWidth
            image.drawWidth, image.drawHeight = width, width * ratio
            story += [Spacer(1, 8), image]

    columns = [c for c in (spec.table_columns or package.columns) if c in package.columns] or package.columns
    story.append(_p("Data", s["h2"]))
    if package.rows:
        shown = package.rows[:table_rows]
        data = [columns] + [[_p(fmt_cell(c, row.get(c)), s["small"]) for c in columns] for row in shown]
        story.append(_table(data))
        if len(package.rows) > len(shown):
            story.append(_p(f"First {len(shown)} of {len(package.rows)} rows; the CSV/XLSX exports hold all rows.", s["meta"]))
    else:
        story.append(_p("The query returned no rows.", s["body"]))
    if package.masked_columns:
        story.append(_p(f"Personal data masked by policy {package.policy_version}: {', '.join(package.masked_columns)}.", s["meta"]))

    checks = [["Check", "Result", "Detail"]] + [
        [c.name, "PASS" if c.passed else "FAIL", _p(c.detail, s["small"])] for c in package.verification.checks
    ]
    story += [_p("Verification (deterministic)", s["h2"]), _table(checks, [4 * cm, 1.4 * cm, width - 5.4 * cm])]

    story += [PageBreak(), _p("Appendix A - SQL", s["h2"]),
              Preformatted("\n".join(textwrap.fill(line, 110, subsequent_indent="    ") or line
                                     for line in package.sql.splitlines()), s["code"])]
    meta = package.run_meta or {}
    provenance = [
        ["Request id", package.request_id],
        *([["Frozen report", package.report_ref]] if package.report_ref else []),
        ["Application", f"{package.app_name} ({package.app_id})"],
        ["Environment", meta.get("environment", "")],
        ["Database adapter", meta.get("adapter", "")],
        ["SQL hash", package.sql_hash],
        ["Report hash", package.report_hash],
        ["Knowledge index", meta.get("index_version") or "-"],
        ["Data policy", package.policy_version],
        ["Prompt versions", _p(", ".join(f"{k} {v}" for k, v in sorted(meta.get("prompt_versions", {}).items())), s["small"])],
        ["Models", _p(", ".join(f"{k}: {v}" for k, v in sorted(meta.get("llm_profiles", {}).items())), s["small"])],
    ]
    for approval in package.approvals:
        if approval.decision == "approve":
            provenance.append([f"{approval.kind.upper()} approved by",
                               f"{approval.actor} at {approval.timestamp:%Y-%m-%d %H:%M:%S} UTC (hash {approval.artifact_hash[:12]})"])
    story += [KeepTogether([_p("Appendix B - Provenance", s["h2"]),
                            _table([[k, v] for k, v in provenance], [4 * cm, width - 4 * cm], header=False)])]

    def footer(canvas, document) -> None:
        canvas.saveState()
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(MUTED)
        canvas.drawString(1.8 * cm, 1 * cm, f"ReportBox | {package.request_id} | sql {package.sql_hash[:12]}")
        canvas.drawRightString(A4[0] - 1.8 * cm, 1 * cm, f"page {document.page}")
        canvas.restoreState()

    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return path
