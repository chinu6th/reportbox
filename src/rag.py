from pathlib import Path
from typing import Iterable

import chromadb
from chromadb.utils import embedding_functions
from openai import OpenAI
from pypdf import PdfReader
from docx import Document as DocxDocument
from openpyxl import load_workbook

from .config import CHROMA_PATH, EMBEDDING_MODEL, OPENAI_API_KEY


class RAG:
    def __init__(self) -> None:
        self.client = chromadb.PersistentClient(path=CHROMA_PATH)
        if OPENAI_API_KEY:
            openai_embedding = embedding_functions.OpenAIEmbeddingFunction(
                api_key=OPENAI_API_KEY,
                model_name=EMBEDDING_MODEL,
            )
        else:
            openai_embedding = embedding_functions.DefaultEmbeddingFunction()
        self.collection = self.client.get_or_create_collection(
            "reportbox",
            embedding_function=openai_embedding,
        )

    def _read_file(self, path: Path) -> str:
        if path.suffix.lower() == ".pdf":
            return "\n".join(page.extract_text() or "" for page in PdfReader(path).pages)
        if path.suffix.lower() in {".docx", ".doc"}:
            if path.suffix.lower() == ".doc":
                raise ValueError("Legacy .doc format is not supported; convert it to .docx")
            return "\n".join(paragraph.text for paragraph in DocxDocument(path).paragraphs)
        if path.suffix.lower() in {".xlsx", ".xls"}:
            if path.suffix.lower() == ".xls":
                raise ValueError("Legacy .xls format is not supported; convert it to .xlsx")
            workbook = load_workbook(path, read_only=True, data_only=True)
            lines = []
            for sheet in workbook:
                for row in sheet.iter_rows(values_only=True):
                    lines.append("\t".join("" if value is None else str(value) for value in row))
            return "\n".join(lines)
        if path.suffix.lower() in {".txt", ".md", ".csv"}:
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

    def retrieve(self, query: str, top_k: int = 5) -> list[dict]:
        result = self.collection.query(query_texts=[query], n_results=top_k)
        documents = result.get("documents", [[]])[0]
        metadatas = result.get("metadatas", [[]])[0]
        distances = result.get("distances", [[]])[0]
        return [
            {"text": text, "metadata": metadata, "distance": distance}
            for text, metadata, distance in zip(documents, metadatas, distances)
        ]


rag = RAG()
