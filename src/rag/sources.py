"""Load an application's controlled knowledge folder into chunks for the offline index.

Every project document placed in ``knowledge/<app>/`` (subfolders included) grounds the answers.
Recognised sources (any may be absent; at least one is required):
- data_dictionary.yaml   : one chunk per table and one per column       (doc_type: table / column)
- glossary.yaml          : one chunk per business term                  (doc_type: glossary)
- sample_queries.sql     : one chunk per "-- name:" query               (doc_type: sample_query)
- links.yaml             : one chunk per project document link          (doc_type: link; links are not fetched)
- *.md / *.txt / *.docx / *.pdf : heading-aware token chunks            (doc_type: from folder or file name)
- *.xlsx / *.csv         : one chunk per row, "header: value; ..."      (mapping and lineage sheets)
The doc_type of a document comes from a word in its folder or file name: mapping, lineage, architecture,
dictionary, data_model, metrics, overview (e.g. lineage/orders_lineage.xlsx -> lineage); otherwise "document".
policy.yaml and smoke_queries.yaml are configuration, not knowledge, and are skipped.
User uploads are never read from here (P4).
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from ..observability.errors import RAG_BUILD, ReportBoxError
from .chunker import section_chunks

SKIP = {"policy.yaml", "smoke_queries.yaml"}
# a word in the folder or file name -> doc_type (first match wins)
DOC_TYPES = (("lineage", "lineage"), ("mapping", "mapping"), ("architecture", "architecture"),
             ("dictionary", "dictionary"), ("data_model", "data_model"), ("metrics", "metric"),
             ("overview", "overview"))
TEXT_TYPES = (".md", ".txt")
BINARY_TYPES = (".docx", ".pdf")
TABLE_TYPES = (".xlsx", ".csv")
MAX_FILE_MB = 50
MAX_ROWS = 5000          # rows indexed per sheet; more is reported as a warning
MAX_CELL = 300           # characters kept per cell


@dataclass
class Chunk:
    id: str
    text: str
    doc_type: str
    source_path: str
    table: str = ""
    column: str = ""
    title: str = ""
    ambiguous: bool = False
    tables: list[str] = field(default_factory=list)

    def metadata(self) -> dict[str, Any]:
        return {
            "source_id": self.id, "doc_type": self.doc_type, "source_path": self.source_path,
            "table": self.table, "column": self.column, "title": self.title,
            "ambiguous": self.ambiguous, "tables": ",".join(self.tables),
        }


@dataclass
class KnowledgeLoad:
    chunks: list[Chunk]
    sources: list[dict[str, Any]]
    warnings: list[str]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _yaml(path: Path) -> dict[str, Any]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as error:
        raise ReportBoxError(RAG_BUILD, f"{path.name} is not valid YAML: {error}", file=str(path)) from None
    if not isinstance(data, dict):
        raise ReportBoxError(RAG_BUILD, f"{path.name} must contain a mapping", file=str(path))
    return data


def _dictionary(path: Path, rel: str, warnings: list[str]) -> list[Chunk]:
    data = _yaml(path)
    if data.get("status") != "reviewed":
        warnings.append(f"{path.name} status is '{data.get('status')}', not 'reviewed'")
    chunks = []
    for table in data.get("tables") or []:
        name = table.get("name")
        columns = table.get("columns") or []
        if not name or not columns:
            raise ReportBoxError(RAG_BUILD, f"{path.name}: every table needs a name and columns", file=str(path))
        keys = [f"{c['name']} {c['key']}" for c in columns if c.get("key")]
        chunks.append(Chunk(
            id=f"table:{name}", doc_type="table", source_path=rel, table=name, title=f"Table {name}",
            text=(f"Table {name}: {table.get('description', '')}\nGrain: {table.get('grain', '')}\n"
                  f"Columns: {', '.join(c['name'] for c in columns)}\nKeys: {'; '.join(keys)}"),
        ))
        for column in columns:
            parts = [f"Column {name}.{column['name']} ({column.get('type', '')}) in table {name}.",
                     f"Meaning: {column.get('meaning', '')}"]
            if column.get("categories"):
                parts.append("Allowed values: " + ", ".join(str(v) for v in column["categories"]))
            if column.get("examples"):
                parts.append("Examples: " + ", ".join(str(v) for v in column["examples"]))
            if column.get("range"):
                parts.append(f"Range: {column['range'][0]} to {column['range'][1]}")
            if column.get("key"):
                parts.append(f"Key: {column['key']}")
            if column.get("pii"):
                parts.append("Personal data (PII): mask in reports unless allowed.")
            chunks.append(Chunk(
                id=f"column:{name}.{column['name']}", doc_type="column", source_path=rel,
                table=name, column=column["name"], title=f"{name}.{column['name']}", text="\n".join(parts),
            ))
    return chunks


def _glossary(path: Path, rel: str) -> list[Chunk]:
    chunks = []
    for term in _yaml(path).get("terms") or []:
        maps_to = term.get("maps_to") or ""
        table, column = "", ""
        if maps_to:
            pieces = maps_to.split(".")
            table = ".".join(pieces[:2])
            column = pieces[2] if len(pieces) > 2 else ""
        text = (f"Business term: {term['term']}\nSynonyms: {', '.join(term.get('synonyms') or [])}\n"
                f"Maps to: {maps_to or 'nothing (see definition)'}\nDefinition: {term.get('definition', '')}")
        chunks.append(Chunk(
            id=f"glossary:{term['term'].lower().replace(' ', '_')}", doc_type="glossary", source_path=rel,
            table=table, column=column, title=term["term"], ambiguous=bool(term.get("ambiguous")), text=text,
        ))
    return chunks


def _sample_queries(path: Path, rel: str) -> list[Chunk]:
    chunks = []
    for block in re.split(r"\n(?=-- name:)", path.read_text(encoding="utf-8"))[1:]:
        name = re.search(r"-- name:\s*(\S+)", block).group(1)
        question = (re.search(r"-- question:\s*(.+)", block) or [None, ""])[1]
        sql = "\n".join(line for line in block.splitlines() if not line.startswith("--")).strip()
        chunks.append(Chunk(
            id=f"sample_query:{name}", doc_type="sample_query", source_path=rel, title=name,
            text=f"Sample query: {name}\nQuestion: {question}\nSQL:\n{sql}",
        ))
    return chunks


def doc_type_of(key: str) -> str:
    """'lineage/orders_lineage' -> 'lineage'; a word in the folder or file name decides."""
    words = key.lower().replace("-", "_").replace(" ", "_")
    return next((doc_type for word, doc_type in DOC_TYPES if word in words), "document")


def _text_of(path: Path, warnings: list[str]) -> str:
    """Text of a .md/.txt/.docx/.pdf file, read with the same safe readers as requirement documents."""
    from ..intake.extract import _read_docx, _read_pdf, _read_text, normalise_text

    data = path.read_bytes()
    found: list[str] = []
    suffix = path.suffix.lower()
    text = _read_pdf(data, found) if suffix == ".pdf" else \
        _read_docx(data, found) if suffix == ".docx" else _read_text(data, suffix)
    warnings.extend(f"{path.name}: {w}" for w in found)
    return normalise_text(text)


def _document(path: Path, rel: str, key: str, chunk_tokens: int, overlap: int, warnings: list[str]) -> list[Chunk]:
    doc_type = doc_type_of(key)
    return [
        Chunk(id=f"{doc_type}:{key}:{index}", doc_type=doc_type, source_path=rel, title=title, text=text)
        for index, (title, text) in enumerate(section_chunks(_text_of(path, warnings), chunk_tokens, overlap))
    ]


def _sheets(path: Path) -> list[tuple[str, list[list[Any]]]]:
    if path.suffix.lower() == ".csv":
        import csv

        raw = path.read_bytes()
        text = next((raw.decode(e) for e in ("utf-8-sig", "cp1252") if _decodes(raw, e)), "")
        return [(path.stem, list(csv.reader(text.splitlines())))]
    from openpyxl import load_workbook

    book = load_workbook(path, read_only=True, data_only=True)
    try:
        return [(sheet.title, [list(r) for r in sheet.iter_rows(values_only=True)]) for sheet in book.worksheets]
    finally:
        book.close()


def _decodes(raw: bytes, encoding: str) -> bool:
    try:
        raw.decode(encoding)
        return True
    except UnicodeDecodeError:
        return False


def _cell(value: Any) -> str:
    return " ".join(str(value).split())[:MAX_CELL] if value is not None else ""


def _rows(path: Path, rel: str, key: str, warnings: list[str]) -> list[Chunk]:
    """One chunk per row of a mapping / lineage / dictionary sheet: 'Source column: x; Target column: y'."""
    doc_type = doc_type_of(key)
    label = {"mapping": "Mapping", "lineage": "Data lineage", "dictionary": "Data dictionary"}.get(doc_type, "Table")
    chunks = []
    for sheet, rows in _sheets(path):
        rows = [[_cell(v) for v in row] for row in rows]
        rows = [row for row in rows if any(row)]
        if len(rows) < 2:
            continue
        header = [h or f"column {i + 1}" for i, h in enumerate(rows[0])]
        if len(rows) - 1 > MAX_ROWS:
            warnings.append(f"{path.name} [{sheet}]: only the first {MAX_ROWS} of {len(rows) - 1} rows indexed")
        for number, row in enumerate(rows[1:MAX_ROWS + 1], start=2):
            pairs = "; ".join(f"{h}: {v}" for h, v in zip(header, row) if v)
            chunks.append(Chunk(
                id=f"{doc_type}:{key}:{sheet}:{number}", doc_type=doc_type, source_path=rel,
                title=f"{path.name} [{sheet}] row {number}",
                text=f"{label} ({path.name}, sheet {sheet}, row {number}): {pairs}",
            ))
    return chunks


def _links(path: Path, rel: str) -> list[Chunk]:
    """Project document links: indexed by title and description so answers can cite them (never fetched)."""
    chunks = []
    for index, link in enumerate(_yaml(path).get("links") or []):
        if not link.get("title") or not link.get("url"):
            raise ReportBoxError(RAG_BUILD, f"{path.name}: every link needs a title and a url", file=str(path))
        kind = link.get("kind") or doc_type_of(link["title"])
        chunks.append(Chunk(
            id=f"link:{index}:{link['title'].lower().replace(' ', '_')[:60]}", doc_type="link", source_path=rel,
            title=link["title"],
            text=(f"Project document: {link['title']} ({kind})\nLink: {link['url']}\n"
                  f"{link.get('description', '')}").strip(),
        ))
    return chunks


def _knowledge_files(knowledge_dir: Path) -> list[Path]:
    return sorted(p for p in knowledge_dir.rglob("*")
                  if p.is_file() and p.name not in SKIP and not any(part.startswith((".", "~$"))
                                                                     for part in p.relative_to(knowledge_dir).parts))


def load_knowledge(knowledge_dir: Path, root: Path, chunk_tokens: int, overlap: int) -> KnowledgeLoad:
    if not knowledge_dir.is_dir():
        raise ReportBoxError(RAG_BUILD, f"Knowledge folder not found: {knowledge_dir}", folder=str(knowledge_dir))
    chunks: list[Chunk] = []
    sources: list[dict[str, Any]] = []
    warnings: list[str] = []
    for path in _knowledge_files(knowledge_dir):
        rel = path.relative_to(root).as_posix() if path.is_relative_to(root) else str(path)
        key = path.relative_to(knowledge_dir).with_suffix("").as_posix()  # 'overview', 'lineage/orders'
        suffix = path.suffix.lower()
        if path.stat().st_size > MAX_FILE_MB * 1024 * 1024:
            warnings.append(f"{key}{suffix} skipped (larger than {MAX_FILE_MB} MB)")
            continue
        try:
            if path.name == "data_dictionary.yaml":
                found = _dictionary(path, rel, warnings)
            elif path.name == "glossary.yaml":
                found = _glossary(path, rel)
            elif path.name == "links.yaml":
                found = _links(path, rel)
            elif suffix == ".sql":
                found = _sample_queries(path, rel)
            elif suffix in TEXT_TYPES + BINARY_TYPES:
                found = _document(path, rel, key, chunk_tokens, overlap, warnings)
            elif suffix in TABLE_TYPES:
                found = _rows(path, rel, key, warnings)
            else:
                warnings.append(f"{key}{suffix} skipped (unsupported knowledge file type)")
                continue
        except ReportBoxError as error:
            if error.code == RAG_BUILD:
                raise
            warnings.append(f"{key}{suffix} skipped ({error.message})")  # e.g. an encrypted or scanned PDF
            continue
        except Exception as error:  # noqa: BLE001 - a damaged spreadsheet must not stop the whole build
            warnings.append(f"{key}{suffix} skipped ({type(error).__name__}: {error})")
            continue
        chunks.extend(found)
        sources.append({"path": rel, "sha256": _sha(path), "chunks": len(found)})
    if not chunks:
        raise ReportBoxError(RAG_BUILD, f"No knowledge chunks found in {knowledge_dir}")

    ids = [chunk.id for chunk in chunks]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise ReportBoxError(RAG_BUILD, f"Duplicate knowledge ids: {duplicates}")

    table_names = sorted({c.table for c in chunks if c.doc_type == "table"})
    for chunk in chunks:  # tag every chunk with the tables it mentions
        lowered = chunk.text.lower()
        chunk.tables = [t for t in table_names if t.split(".")[-1].lower() in lowered or t == chunk.table]
    return KnowledgeLoad(chunks, sources, warnings)


def file_hashes(knowledge_dir: Path, root: Path) -> dict[str, str]:
    return {
        (p.relative_to(root).as_posix() if p.is_relative_to(root) else str(p)): _sha(p)
        for p in _knowledge_files(knowledge_dir)
    } if knowledge_dir.is_dir() else {}
