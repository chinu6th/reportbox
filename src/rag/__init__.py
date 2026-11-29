"""Retrieval: offline index builder (build_index), read-only retriever, context builder (P4).

The application imports only the retriever and the context builder. Writing to the
vector store happens exclusively in ``src/rag/build_index.py``, run from the command line.
"""
from .context_builder import build_context, render_context
from .retriever import Retriever, get_retriever, reset_retriever

__all__ = ["Retriever", "build_context", "get_retriever", "render_context", "reset_retriever"]
