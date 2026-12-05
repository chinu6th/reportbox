"""Token-based chunking (checkpoint 3: ~200 tokens with 50-token overlap).

Markdown is split by headings first, so a chunk never mixes two sections, and
each chunk carries its heading path. Structured sources (dictionary rows, glossary
terms, sample queries) are chunked one item per chunk by the source loader instead.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Callable


@dataclass(frozen=True)
class Tokenizer:
    name: str
    encode: Callable[[str], list]
    decode: Callable[[list], str]

    def count(self, text: str) -> int:
        return len(self.encode(text))


@lru_cache(maxsize=1)
def get_tokenizer() -> Tokenizer:
    try:
        import tiktoken

        encoding = tiktoken.get_encoding("cl100k_base")
        return Tokenizer("cl100k_base", encoding.encode, encoding.decode)
    except Exception:  # offline without a cached BPE file: approximate with words
        return Tokenizer("words", lambda text: text.split(), lambda tokens: " ".join(tokens))


def token_chunks(text: str, chunk_tokens: int, overlap: int) -> list[str]:
    tokenizer = get_tokenizer()
    tokens = tokenizer.encode(text)
    if len(tokens) <= chunk_tokens:
        return [text.strip()] if text.strip() else []
    step = max(1, chunk_tokens - overlap)
    chunks = []
    for start in range(0, len(tokens), step):
        piece = tokenizer.decode(tokens[start:start + chunk_tokens]).strip()
        if piece:
            chunks.append(piece)
        if start + chunk_tokens >= len(tokens):
            break
    return chunks


def split_sections(markdown: str) -> list[tuple[list[str], str]]:
    """Return (heading path, body) pairs; text before the first heading has an empty path."""
    sections: list[tuple[list[str], str]] = []
    path: list[str] = []
    body: list[str] = []
    for line in markdown.splitlines():
        match = re.match(r"^(#{1,6})\s+(.*)", line)
        if match:
            if any(part.strip() for part in body):
                sections.append((list(path), "\n".join(body).strip()))
            level = len(match.group(1))
            path = path[: level - 1] + [match.group(2).strip()]
            body = []
        else:
            body.append(line)
    if any(part.strip() for part in body):
        sections.append((list(path), "\n".join(body).strip()))
    return sections


def section_chunks(markdown: str, chunk_tokens: int, overlap: int) -> list[tuple[str, str]]:
    """(title, text) chunks; long sections are split with overlap and keep their heading."""
    tokenizer = get_tokenizer()
    result = []
    for path, body in split_sections(markdown):
        title = " > ".join(path)
        prefix = f"{title}\n" if title else ""
        if tokenizer.count(prefix + body) <= chunk_tokens:
            result.append((title, prefix + body))
            continue
        budget = max(20, chunk_tokens - tokenizer.count(prefix))
        for piece in token_chunks(body, budget, min(overlap, budget // 2)):
            result.append((title, prefix + piece))
    return result
