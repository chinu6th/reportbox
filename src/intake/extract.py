"""Requirement-document intake: validate an uploaded file and extract its text locally.

Rules (limits come from settings.intake):
- extension must be allowed; size within max_file_mb; file not empty
- the content must match the extension (magic bytes / structure), not just the name
- reject macro-enabled, encrypted/password-protected, corrupted and text-less (scanned) files
- keep headings, list items and table rows readable; normalise whitespace
- truncate to max_chars with a warning; record the SHA-256 of the original bytes
The text is business intent only. It is never written to the knowledge index (P4).
"""
from __future__ import annotations

import hashlib
import io
import re
import zipfile
from pathlib import PurePath
from typing import Any

from ..contracts import IntakeDocument
from ..observability import Event, ReportBoxError, log_event
from ..observability.errors import (
    INTAKE_CORRUPT,
    INTAKE_EMPTY,
    INTAKE_ENCRYPTED,
    INTAKE_MACRO,
    INTAKE_MISMATCH,
    INTAKE_NO_TEXT,
    INTAKE_SIZE,
    INTAKE_TYPE,
)

MIME_TYPES = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".txt": "text/plain",
    ".md": "text/markdown",
}
PDF_MAGIC = b"%PDF-"
ZIP_MAGIC = b"PK\x03\x04"
OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"  # legacy Office / encrypted OOXML container


def _safe_name(filename: str) -> str:
    name = PurePath(filename.replace("\\", "/")).name
    return re.sub(r"[^\w.\- ()]", "_", name)[:200] or "upload"


def normalise_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace(" ", " ")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


# --------------------------------------------------------------------------- format readers
def _read_pdf(data: bytes, warnings: list[str]) -> str:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    if not data.startswith(PDF_MAGIC):
        raise ReportBoxError(INTAKE_MISMATCH, "File is named .pdf but is not a PDF")
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise ReportBoxError(INTAKE_ENCRYPTED, "PDF is encrypted or password protected")
        pages = [page.extract_text() or "" for page in reader.pages]
    except ReportBoxError:
        raise
    except (PdfReadError, ValueError, KeyError, TypeError, OSError) as error:
        raise ReportBoxError(INTAKE_CORRUPT, f"PDF cannot be read: {type(error).__name__}: {error}") from None
    empty = [str(i) for i, text in enumerate(pages, start=1) if not text.strip()]
    if pages and len(empty) == len(pages):
        raise ReportBoxError(INTAKE_NO_TEXT, "PDF has no extractable text (scanned images are not supported)")
    if empty:
        warnings.append(f"pages without extractable text: {', '.join(empty)}")
    return "\n\n".join(text for text in pages if text.strip())


def _docx_blocks(document: Any) -> list[str]:
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    blocks: list[str] = []
    for child in document.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            paragraph = Paragraph(child, document)
            text = paragraph.text.strip()
            if not text:
                continue
            style = (paragraph.style.name if paragraph.style is not None else "") or ""
            heading = re.match(r"Heading (\d)", style)
            if heading:
                blocks.append(f"{'#' * int(heading.group(1))} {text}")
            elif style.startswith("List") or child.find(".//{*}numPr") is not None:
                blocks.append(f"- {text}")
            else:
                blocks.append(text)
        elif tag == "tbl":
            rows = []
            for row in Table(child, document).rows:
                cells = []
                for cell in row.cells:
                    value = " ".join(cell.text.split())
                    if not cells or cells[-1] != value:  # merged cells repeat their text
                        cells.append(value)
                rows.append(" | ".join(cells))
            if rows:
                blocks.append("[table]\n" + "\n".join(rows) + "\n[/table]")
    return blocks


def _read_docx(data: bytes, warnings: list[str], max_unzipped_mb: float = 50) -> str:
    if data.startswith(OLE_MAGIC):
        raise ReportBoxError(INTAKE_ENCRYPTED, "Document is password protected (or a legacy .doc renamed to .docx)")
    if not data.startswith(ZIP_MAGIC):
        raise ReportBoxError(INTAKE_MISMATCH, "File is named .docx but is not a Word document")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = set(archive.namelist())
            unzipped = sum(info.file_size for info in archive.infolist())
    except zipfile.BadZipFile as error:
        raise ReportBoxError(INTAKE_CORRUPT, f"Word document cannot be read: {error}") from None
    if unzipped > max_unzipped_mb * 1024 * 1024:  # zipfile also enforces the declared sizes while reading
        raise ReportBoxError(INTAKE_SIZE, f"Document expands to {unzipped / 1048576:.1f} MB when unpacked; "
                                          f"limit is {max_unzipped_mb} MB")
    if "word/document.xml" not in names:
        raise ReportBoxError(INTAKE_MISMATCH, "Archive is not a Word document (word/document.xml missing)")
    if any(name.lower().endswith("vbaproject.bin") for name in names):
        raise ReportBoxError(INTAKE_MACRO, "Macro-enabled documents are not accepted")
    try:
        from docx import Document

        document = Document(io.BytesIO(data))
    except Exception as error:  # python-docx raises several unrelated types
        raise ReportBoxError(INTAKE_CORRUPT, f"Word document cannot be read: {type(error).__name__}: {error}") from None
    if any(name.startswith("word/media/") for name in names):
        warnings.append("images in the document were ignored")
    return "\n\n".join(_docx_blocks(document))


def _read_text(data: bytes, extension: str) -> str:
    if b"\x00" in data[:8192] or data.startswith((PDF_MAGIC, ZIP_MAGIC, OLE_MAGIC)):
        raise ReportBoxError(INTAKE_MISMATCH, f"File is named {extension} but contains binary data")
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ReportBoxError(INTAKE_MISMATCH, "Text file is not UTF-8 or Windows-1252 encoded")


# --------------------------------------------------------------------------- public API
def extract_document(filename: str, data: bytes, config: Any = None) -> IntakeDocument:
    if config is None:
        from ..config import get_config

        config = get_config()
    limits = config.settings.intake
    name = _safe_name(filename)
    extension = PurePath(name).suffix.lower()
    sha = hashlib.sha256(data).hexdigest()
    fields = {"file_name": name, "extension": extension, "size_bytes": len(data), "sha256": sha[:12]}

    try:
        if extension not in {ext.lower() for ext in limits.allowed_extensions} or extension not in MIME_TYPES:
            raise ReportBoxError(INTAKE_TYPE, f"File type '{extension or '(none)'}' is not supported",
                                 allowed=limits.allowed_extensions)
        if not data:
            raise ReportBoxError(INTAKE_EMPTY, "File is empty")
        if len(data) > limits.max_file_mb * 1024 * 1024:
            raise ReportBoxError(INTAKE_SIZE, f"File is {len(data) / 1048576:.1f} MB; limit is {limits.max_file_mb} MB")
        log_event(Event.INTAKE_VALIDATED, f"{name} accepted for extraction", **fields)

        warnings: list[str] = []
        if extension == ".pdf":
            raw = _read_pdf(data, warnings)
        elif extension == ".docx":
            raw = _read_docx(data, warnings, limits.max_unzipped_mb)
        else:
            raw = _read_text(data, extension)
        text = normalise_text(raw)
        if not text:
            raise ReportBoxError(INTAKE_NO_TEXT, "No text found in the file")
    except ReportBoxError as error:
        log_event(Event.INTAKE_REJECTED, error.message, outcome="warn", error_code=error.code, **fields)
        raise

    truncated = len(text) > limits.max_chars
    if truncated:
        text = text[: limits.max_chars]
        warnings.append(f"text truncated to {limits.max_chars} characters")
    document = IntakeDocument(
        filename=name, extension=extension, mime_type=MIME_TYPES[extension], size_bytes=len(data),
        sha256=sha, text=text, char_count=len(text), truncated=truncated, warnings=warnings,
    )
    log_event(Event.INTAKE_EXTRACTED, f"{document.char_count} characters extracted", outcome="warn" if warnings else "ok",
              chars=document.char_count, truncated=truncated, warnings=warnings, **fields)
    return document
