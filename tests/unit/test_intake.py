"""Requirement-document intake: validation and local text extraction."""
import hashlib
import io
import zipfile

import pytest

from src.config import load_config
from src.intake import extract_document, normalise_text
from src.observability import ReportBoxError


def _pdf(text: str | None) -> bytes:
    from reportlab.pdfgen import canvas

    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer)
    if text:
        pdf.drawString(72, 720, text)
    else:
        pdf.rect(72, 600, 200, 100, fill=1)  # an image-like page with no text
    pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def _docx() -> bytes:
    from docx import Document

    document = Document()
    document.add_heading("Regional AUM summary", level=1)
    document.add_paragraph("Show AUM by segment and domicile at the latest month-end.")
    document.add_paragraph("Include UHNW clients", style="List Bullet")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "Metric", "Grouping"
    table.cell(1, 0).text, table.cell(1, 1).text = "AUM", "segment"
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def code_of(filename: str, data: bytes, config=None) -> str:
    with pytest.raises(ReportBoxError) as error:
        extract_document(filename, data, config)
    return error.value.code


def test_text_file_is_normalised_and_hashed():
    data = "Top 10 customers   by AUM\r\n\r\n\r\n\r\nfor 2024\t please".encode("utf-8")
    document = extract_document("../../secret/request.txt", data)
    assert document.filename == "request.txt"  # path parts are stripped
    assert document.text == "Top 10 customers by AUM\n\nfor 2024 please"
    assert document.sha256 == hashlib.sha256(data).hexdigest()
    assert document.mime_type == "text/plain" and not document.truncated


def test_markdown_and_windows_1252_text():
    assert extract_document("brief.md", "# Title\nCafé revenue".encode("cp1252")).text == "# Title\nCafé revenue"


def test_pdf_text_is_extracted():
    document = extract_document("brd.pdf", _pdf("Monthly revenue trend for 2024"))
    assert "Monthly revenue trend for 2024" in document.text
    assert document.mime_type == "application/pdf"


def test_docx_keeps_headings_lists_and_tables():
    text = extract_document("brd.docx", _docx()).text
    assert "# Regional AUM summary" in text
    assert "- Include UHNW clients" in text
    assert "[table]\nMetric | Grouping\nAUM | segment\n[/table]" in text


@pytest.mark.parametrize("filename, data, code", [
    ("tool.exe", b"MZ...", "RB-INTAKE-001"),
    ("noext", b"hello", "RB-INTAKE-001"),
    ("empty.txt", b"", "RB-INTAKE-003"),
    ("fake.pdf", b"just text pretending", "RB-INTAKE-004"),
    ("fake.docx", b"%PDF-1.4 not a docx", "RB-INTAKE-004"),
    ("binary.txt", b"abc\x00def", "RB-INTAKE-004"),
    ("broken.pdf", b"%PDF-1.4\nthis is not a real pdf", "RB-INTAKE-008"),
    ("locked.docx", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 100, "RB-INTAKE-006"),
    ("whitespace.txt", b"   \n\n  ", "RB-INTAKE-007"),
])
def test_rejections(filename, data, code):
    assert code_of(filename, data) == code


def test_scanned_pdf_is_rejected():
    assert code_of("scan.pdf", _pdf(None)) == "RB-INTAKE-007"


def test_encrypted_pdf_is_rejected():
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter()
    writer.append(PdfReader(io.BytesIO(_pdf("secret plan"))))
    writer.encrypt("pw")
    buffer = io.BytesIO()
    writer.write(buffer)
    assert code_of("locked.pdf", buffer.getvalue()) == "RB-INTAKE-006"


def test_macro_enabled_docx_is_rejected():
    buffer = io.BytesIO(_docx())
    with zipfile.ZipFile(buffer, "a") as archive:
        archive.writestr("word/vbaProject.bin", b"macro")
    assert code_of("macro.docx", buffer.getvalue()) == "RB-INTAKE-005"


def test_size_and_character_limits(monkeypatch):
    monkeypatch.setenv("RB__SETTINGS__INTAKE__MAX_FILE_MB", "0.0001")
    assert code_of("big.txt", b"x" * 500, load_config()) == "RB-INTAKE-002"

    monkeypatch.setenv("RB__SETTINGS__INTAKE__MAX_FILE_MB", "10")
    monkeypatch.setenv("RB__SETTINGS__INTAKE__MAX_CHARS", "20")
    document = extract_document("long.txt", b"a" * 50, load_config())
    assert document.truncated and document.char_count == 20
    assert any("truncated" in warning for warning in document.warnings)


def test_rejection_is_logged_with_code(log_lines):
    from src.observability import setup_logging

    setup_logging()
    code_of("tool.exe", b"x")
    line = next(line for line in log_lines() if line["event"] == "intake.rejected")
    assert line["error_code"] == "RB-INTAKE-001" and line["file_name"] == "tool.exe"


def test_normalise_text_keeps_paragraphs():
    assert normalise_text("a  b\n\n\n\nc d ") == "a b\n\nc d"
