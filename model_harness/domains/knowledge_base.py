"""
Document Ingester & Knowledge Base — Phase 7

Provides the RAG (Retrieval-Augmented Generation) engine for domain
adaptation. Documents are ingested, chunked, embedded, and stored
for semantic retrieval at query time.

Implements:
  - AC-7.6 through AC-7.10: RAG retrieval quality, thresholding,
    deduplication, hybrid retrieval
  - AC-7.11 through AC-7.15: KB management (ingest, remove, refresh)
"""

from __future__ import annotations

import json
import math
import logging
from pathlib import Path
from typing import Any, Callable, Optional
from model_harness.domains.dtos import (
    DocumentChunk,
    KnowledgeBaseError,
    hash_content,
)

logger = logging.getLogger(__name__)


# ================================================================
# Document Ingester
# ================================================================

class DocumentIngester:
    """Ingest documents and prepare them for embedding.

    Supports chunking via three strategies:
      - FIXED:     Fixed-size word chunks with overlap
      - SEMANTIC:  Paragraph-boundary-aware chunking
      - RECURSIVE: Recursive character splitting

    Supported file types:
      .txt, .md, .py, .js, .ts, .java, .cpp, .h,
      .yaml, .yml, .json, .csv, .rst, .html, .css
    """

    SUPPORTED_EXTENSIONS = {
        ".txt", ".md", ".py", ".js", ".ts", ".java", ".cpp", ".h",
        ".yaml", ".yml", ".json", ".csv", ".rst", ".html", ".css",
    }

    def __init__(
        self,
        chunk_size: int = 512,
        chunk_overlap: int = 64,
        strategy: str = "semantic",
    ) -> None:
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self.strategy = strategy

    def ingest_file(self, filepath: str) -> list[DocumentChunk]:
        """Ingest a single file and return chunks.

        Args:
            filepath: Path to the file to ingest.

        Returns:
            List of DocumentChunk objects.

        Raises:
            FileNotFoundError: If the file does not exist.
            ValueError: If the file type is not supported.
        """
        path = Path(filepath)
        if not path.exists():
            raise FileNotFoundError(f"File not found: {filepath}")
        if path.suffix not in self.SUPPORTED_EXTENSIONS:
            raise ValueError(f"Unsupported file type: {path.suffix}")

        content = path.read_text(encoding="utf-8", errors="replace")
        return self.chunk_document(content, str(path))

    def ingest_directory(
        self,
        directory: str,
        pattern: str = "**/*",
        progress_callback: Optional[Callable[[str, int], None]] = None,
    ) -> list[DocumentChunk]:
        """Ingest all supported files in a directory recursively.

        Args:
            directory: Root directory to scan.
            pattern: Glob pattern (default ``**/*``).
            progress_callback: Optional callback(filepath, file_count).

        Returns:
            List of all chunks from all files.
        """
        path = Path(directory)
        all_chunks: list[DocumentChunk] = []
        count = 0

        for filepath in sorted(path.glob(pattern)):
            if filepath.suffix not in self.SUPPORTED_EXTENSIONS:
                continue
            if not filepath.is_file():
                continue
            try:
                chunks = self.ingest_file(str(filepath))
                all_chunks.extend(chunks)
                count += 1
                if progress_callback:
                    progress_callback(str(filepath), count)
            except Exception as e:
                logger.warning("Failed to ingest %s: %s", filepath, e)

        return all_chunks

    def chunk_document(
        self, content: str, source: str = ""
    ) -> list[DocumentChunk]:
        """Split a document into overlapping chunks.

        Dispatches to the appropriate chunking strategy.

        Args:
            content: Raw text content.
            source: Source file path for metadata.

        Returns:
            List of DocumentChunk objects.
        """
        if self.strategy == "semantic":
            return self._chunk_semantic(content, source)
        elif self.strategy == "recursive":
            return self._chunk_recursive(content, source)
        else:
            return self._chunk_fixed(content, source)

    # ------------------------------------------------------------------ #
    # Chunking Strategies
    # ------------------------------------------------------------------ #

    def _chunk_fixed(
        self, content: str, source: str
    ) -> list[DocumentChunk]:
        """Fixed-size word chunks with overlap."""
        chunks: list[DocumentChunk] = []
        words = content.split()

        if len(words) <= self.chunk_size:
            cid = hash_content(content)
            return [DocumentChunk(
                id=cid,
                content=content,
                metadata={"source": source, "chunk": 0},
                source_file=source,
                chunk_index=0,
            )]

        start = 0
        index = 0
        while start < len(words):
            end = min(start + self.chunk_size, len(words))
            chunk_text = " ".join(words[start:end])
            cid = hash_content(chunk_text)
            chunks.append(DocumentChunk(
                id=cid,
                content=chunk_text,
                metadata={
                    "source": source,
                    "chunk": index,
                    "start_word": start,
                    "end_word": end,
                },
                source_file=source,
                chunk_index=index,
            ))
            start += self.chunk_size - self.chunk_overlap
            index += 1

        return chunks

    def _chunk_semantic(
        self, content: str, source: str
    ) -> list[DocumentChunk]:
        """Paragraph-boundary-aware chunking.

        Splits on double-newlines (paragraphs), then merges/splits
        paragraphs to approximate the target chunk size.
        """
        chunks: list[DocumentChunk] = []
        paragraphs = [p.strip() for p in content.split("\n\n") if p.strip()]

        if not paragraphs:
            return self._chunk_fixed(content, source)

        current_words: list[str] = []
        current_paras: list[str] = []
        index = 0

        for para in paragraphs:
            para_words = para.split()

            if len(current_words) + len(para_words) > self.chunk_size and current_words:
                # Flush current buffer
                chunk_text = " ".join(current_words)
                cid = hash_content(chunk_text)
                chunks.append(DocumentChunk(
                    id=cid,
                    content=chunk_text,
                    metadata={"source": source, "chunk": index},
                    source_file=source,
                    chunk_index=index,
                ))
                index += 1
                # Overlap: keep last N words
                overlap = current_words[-self.chunk_overlap:] if self.chunk_overlap > 0 else []
                current_words = list(overlap)
                current_paras = []

            current_words.extend(para_words)
            current_paras.append(para)

        # Flush remaining
        if current_words:
            chunk_text = " ".join(current_words)
            cid = hash_content(chunk_text)
            chunks.append(DocumentChunk(
                id=cid,
                content=chunk_text,
                metadata={"source": source, "chunk": index},
                source_file=source,
                chunk_index=index,
            ))

        return chunks

    def _chunk_recursive(
        self, content: str, source: str
    ) -> list[DocumentChunk]:
        """Recursive character splitting.

        Splits on ``\\n\\n``, then ``\\n``, then ``. ``, then spaces,
        recursing until chunks fit the target size.
        """
        target_chars = self.chunk_size * 5  # approximate words→chars
        chunks_text = self._recursive_split(
            content, target_chars, ["\n\n", "\n", ". ", " "]
        )
        result: list[DocumentChunk] = []
        for i, text in enumerate(chunks_text):
            text = text.strip()
            if not text:
                continue
            cid = hash_content(text)
            result.append(DocumentChunk(
                id=cid,
                content=text,
                metadata={"source": source, "chunk": i},
                source_file=source,
                chunk_index=i,
            ))
        return result

    def _recursive_split(
        self,
        text: str,
        target_size: int,
        separators: list[str],
    ) -> list[str]:
        """Recursively split text using increasingly fine separators."""
        if len(text) <= target_size or not separators:
            return [text]

        sep = separators[0]
        parts = text.split(sep)
        result: list[str] = []
        buffer = ""

        for part in parts:
            candidate = (buffer + sep + part).strip() if buffer else part
            if len(candidate) <= target_size:
                buffer = candidate
            else:
                if buffer:
                    result.append(buffer)
                # Recurse on the part with finer separators
                if len(part) > target_size and len(separators) > 1:
                    result.extend(
                        self._recursive_split(part, target_size, separators[1:])
                    )
                else:
                    buffer = part
            # Build overlap: keep tail of buffer
        if buffer:
            result.append(buffer)

        return result
