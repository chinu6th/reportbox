"""Load an application's controlled knowledge folder into chunks for the offline index.

Recognised sources (any may be absent; at least one is required):
- data_dictionary.yaml : one chunk per table and one per column       (doc_type: table / column)
- glossary.yaml        : one chunk per business term                  (doc_type: glossary)
- sample_queries.sql   : one chunk per "-- name:" query               (doc_type: sample_query)
- *.md / *.txt         : heading-aware token chunks                   (doc_type: from file name)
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
MD_TYPES = {"data_model": "data_model", "metrics": "metric", "overview": "overview", "architecture": "overview"}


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


def _document(path: Path, rel: str, chunk_tokens: int, overlap: int) -> list[Chunk]:
    doc_type = MD_TYPES.get(path.stem, "document")
    return [
        Chunk(id=f"{doc_type}:{path.stem}:{index}", doc_type=doc_type, source_path=rel, title=title, text=text)
        for index, (title, text) in enumerate(section_chunks(path.read_text(encoding="utf-8"), chunk_tokens, overlap))
    ]


def load_knowledge(knowledge_dir: Path, root: Path, chunk_tokens: int, overlap: int) -> KnowledgeLoad:
    if not knowledge_dir.is_dir():
        raise ReportBoxError(RAG_BUILD, f"Knowledge folder not found: {knowledge_dir}", folder=str(knowledge_dir))
    chunks: list[Chunk] = []
    sources: list[dict[str, Any]] = []
    warnings: list[str] = []
    for path in sorted(p for p in knowledge_dir.iterdir() if p.is_file() and p.name not in SKIP):
        rel = path.relative_to(root).as_posix() if path.is_relative_to(root) else str(path)
        if path.name == "data_dictionary.yaml":
            found = _dictionary(path, rel, warnings)
        elif path.name == "glossary.yaml":
            found = _glossary(path, rel)
        elif path.suffix == ".sql":
            found = _sample_queries(path, rel)
        elif path.suffix in (".md", ".txt"):
            found = _document(path, rel, chunk_tokens, overlap)
        else:
            warnings.append(f"{path.name} skipped (unsupported knowledge file type)")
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
        for p in sorted(knowledge_dir.iterdir()) if p.is_file() and p.name not in SKIP
    } if knowledge_dir.is_dir() else {}
