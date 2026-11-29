"""Prototype RAG store.

Phase 1: the vector-store path and embedding model come from config.
Phase 3 replaces this module with an offline index builder (src/rag/build_index.py)
and a read-only, version-pinned retriever, and removes ``index()`` from the app (P4).
"""
from pathlib import Path
from typing import Iterable

import chromadb
from chromadb.utils import embedding_functions
from docx import Document as DocxDocument
from openpyxl import load_workbook
from pypdf import PdfReader

from .config import get_config


class RAG:
    def __init__(self) -> None:
        config = get_config()
        self.client = chromadb.PersistentClient(path=str(config.path(config.settings.paths.vector_store_dir)))
        embeddings = config.llm.embeddings
        provider = config.llm.providers[embeddings.provider]
        api_key = provider.api_key(embeddings.provider, required=False)
        if embeddings.provider == "openai" and api_key:
            embedding_function = embedding_functions.OpenAIEmbeddingFunction(
                api_key=api_key,
                model_name=embeddings.model,
            )
        else:
            embedding_function = embedding_functions.DefaultEmbeddingFunction()
        self.collection = self.client.get_or_create_collection(
            "reportbox",
            embedding_function=embedding_function,
        )

    def _read_file(self, path: Path) -> str:
        suffix = path.suffix.lower()
        if suffix == ".pdf":
            return "\n".join(page.extract_text() or "" for page in PdfReader(path).pages)
        if suffix == ".docx":
            return "\n".join(paragraph.text for paragraph in DocxDocument(path).paragraphs)
        if suffix == ".xlsx":
            workbook = load_workbook(path, read_only=True, data_only=True)
            lines = []
            for sheet in workbook:
                for row in sheet.iter_rows(values_only=True):
                    lines.append("\t".join("" if value is None else str(value) for value in row))
            return "\n".join(lines)
        if suffix in {".txt", ".md", ".csv"}:
            return path.read_text(encoding="utf-8", errors="replace")
        raise ValueError(f"Unsupported document type: {path.suffix}")

    def index(self, paths: Iterable[Path]) -> int:
        indexed = 0
        for path in paths:
            path = Path(path)
            if not path.exists():
                continue
            text = self._read_file(path)
            chunks = [text[i:i + 1200] for i in range(0, len(text), 1000)]
            if not chunks:
                continue
            ids = [f"{path.name}-{index}" for index in range(len(chunks))]
            self.collection.upsert(
                ids=ids,
                documents=chunks,
                metadatas=[{"source": str(path)} for _ in chunks],
            )
            indexed += len(chunks)
        return indexed

    def retrieve(self, query: str, top_k: int | None = None) -> list[dict]:
        top_k = top_k or get_config().settings.rag.top_k
        result = self.collection.query(query_texts=[query], n_results=top_k)
        documents = result.get("documents", [[]])[0]
        metadatas = result.get("metadatas", [[]])[0]
        distances = result.get("distances", [[]])[0]
        return [
            {"text": text, "metadata": metadata, "distance": distance}
            for text, metadata, distance in zip(documents, metadatas, distances)
        ]


rag = RAG()
