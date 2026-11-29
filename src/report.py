import csv
from pathlib import Path

import pandas as pd
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from .models import ReportResult


def export_csv(result: ReportResult, directory: Path) -> str:
    if not result.approved or not result.verification.get("passed"):
        raise RuntimeError("Delivery blocked: final report approval and verification are required")
    if not result.sql_approved:
        raise RuntimeError("Delivery blocked: SQL approval is required")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "report.csv"
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(result.data[0].keys()) if result.data else ["value"])
        writer.writeheader()
        writer.writerows(result.data)
    return str(path)


def export_excel(result: ReportResult, directory: Path) -> str:
    if not result.approved or not result.verification.get("passed"):
        raise RuntimeError("Delivery blocked: final report approval and verification are required")
    if not result.sql_approved:
        raise RuntimeError("Delivery blocked: SQL approval is required")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "report.xlsx"
    pd.DataFrame(result.data).to_excel(path, index=False)
    return str(path)


def export_pdf(result: ReportResult, directory: Path) -> str:
    if not result.approved or not result.verification.get("passed"):
        raise RuntimeError("Delivery blocked: final report approval and verification are required")
    if not result.sql_approved:
        raise RuntimeError("Delivery blocked: SQL approval is required")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "report.pdf"
    pdf = canvas.Canvas(str(path), pagesize=letter)
    width, height = letter
    y = height - 60
    pdf.setFont("Helvetica-Bold", 16)
    pdf.drawString(50, y, str(result.report.get("title", "Report")))
    y -= 30
    pdf.setFont("Helvetica", 11)
    for line in str(result.report.get("summary", "")).splitlines():
        pdf.drawString(50, y, line[:100])
        y -= 18
    y -= 10
    pdf.setFont("Helvetica-Bold", 12)
    pdf.drawString(50, y, "Key insights")
    y -= 22
    pdf.setFont("Helvetica", 10)
    for insight in result.report.get("insights", []):
        pdf.drawString(60, y, f"- {str(insight)[:100]}")
        y -= 16
    pdf.save()
    return str(path)
