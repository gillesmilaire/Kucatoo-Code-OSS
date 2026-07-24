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
        # Guard: overlap must be < chunk_size // 2 to guarantee forward
        # progress in sliding-window chunkers (otherwise the window can
        # fail to advance on pathological input, hanging indefinitely).
        # This also covers the overlap >= chunk_size case.
        max_overlap = max(0, (self.chunk_size - 1) // 2)
        if self.chunk_overlap > max_overlap:
            self.chunk_overlap = max_overlap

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
            cid = hash_content(f"{source}:0:{content}")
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
            cid = hash_content(f"{source}:{index}:{chunk_text}")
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
            # If a single paragraph exceeds chunk_size, fall back to fixed
            # chunking for that paragraph to keep all sub-chunks sequential
            if len(para_words) > self.chunk_size:
                fixed = self._chunk_fixed(para, source)
                for fc in fixed:
                    fc.chunk_index = index
                    fc.metadata = {**fc.metadata, "source": source, "chunk": index}
                    index += 1
                chunks.extend(fixed)
                continue


            if len(current_words) + len(para_words) > self.chunk_size and current_words:
                # Flush current buffer
                chunk_text = " ".join(current_words)
                cid = hash_content(f"{source}:{index}:{chunk_text}")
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
            cid = hash_content(f"{source}:{index}:{chunk_text}")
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
        index = 0
        for i, text in enumerate(chunks_text):
            text = text.strip()
            if not text:
                continue
            cid = hash_content(f"{source}:{index}:{text}")
            result.append(DocumentChunk(
                id=cid,
                content=text,
                metadata={"source": source, "chunk": index},
                source_file=source,
                chunk_index=index,
            ))
            index += 1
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


# ================================================================
# Knowledge Base
# ================================================================

class KnowledgeBase:
    """Domain-specific knowledge base with RAG retrieval.

    Stores document chunks with embeddings and provides semantic
    search and prompt augmentation.

    Args:
        domain_id: Domain identifier for this KB.
        base_path: Root directory for KB persistence.
        embedding_provider: EmbeddingProvider for query/vector embedding.
        chunk_size: Default chunk size for ingestion.
        chunk_overlap: Default overlap for ingestion.
    """

    def __init__(
        self,
        domain_id: str,
        base_path: str = "knowledge",
        embedding_provider: Any = None,
        chunk_size: int = 512,
        chunk_overlap: int = 64,
    ) -> None:
        self.domain_id = domain_id
        self.base_path = Path(base_path) / domain_id
        self.base_path.mkdir(parents=True, exist_ok=True)
        self._embedder = embedding_provider
        self._index: dict[str, DocumentChunk] = {}
        self._embeddings: dict[str, list[float]] = {}
        self._source_map: dict[str, set[str]] = {}  # source_file → chunk_ids
        self._chunk_size = chunk_size
        self._chunk_overlap = chunk_overlap
        self._load_index()

    @property
    def size(self) -> int:
        """Number of chunks in the knowledge base."""
        return len(self._index)

    @property
    def sources(self) -> list[str]:
        """List of source files indexed."""
        return list(self._source_map.keys())

    # ------------------------------------------------------------------ #
    # Ingestion
    # ------------------------------------------------------------------ #

    async def ingest(
        self,
        filepath: str,
        chunk_size: Optional[int] = None,
        progress_callback: Optional[Callable[[str, int], None]] = None,
    ) -> int:
        """Ingest a single file into the knowledge base.

        Args:
            filepath: Path to the file.
            chunk_size: Override chunk size.
            progress_callback: Optional callback.

        Returns:
            Number of chunks added.

        Note:
            AC-7.11: Document is retrievable within 5s of ingestion.
        """
        cs = chunk_size or self._chunk_size
        ingester = DocumentIngester(
            chunk_size=cs,
            chunk_overlap=self._chunk_overlap,
        )
        chunks = ingester.ingest_file(filepath)

        added = 0
        for chunk in chunks:
            # Embed each chunk
            if self._embedder:
                try:
                    chunk.embedding = await self._embedder.embed(chunk.content)
                except Exception as e:
                    logger.debug("Embedding failed for chunk %s: %s", chunk.id, e)
                    chunk.embedding = None

            self._index[chunk.id] = chunk
            if chunk.embedding:
                self._embeddings[chunk.id] = chunk.embedding

            # Track source
            if chunk.source_file not in self._source_map:
                self._source_map[chunk.source_file] = set()
            self._source_map[chunk.source_file].add(chunk.id)
            added += 1

        self._persist_index()

        if progress_callback:
            progress_callback(filepath, added)

        return added

    async def ingest_directory(
        self,
        directory: str,
        chunk_size: Optional[int] = None,
        progress_callback: Optional[Callable[[str, int], None]] = None,
    ) -> int:
        """Ingest all supported files from a directory.

        Args:
            directory: Root directory to ingest.
            chunk_size: Override chunk size.
            progress_callback: Optional callback(filepath, file_count).

        Returns:
            Total number of chunks added.

        Note:
            AC-7.12: ``ingest_directory("./docs/")`` with 50 files → all
            indexed, progress callback emits per-file.
        """
        cs = chunk_size or self._chunk_size
        ingester = DocumentIngester(
            chunk_size=cs,
            chunk_overlap=self._chunk_overlap,
        )

        file_count = 0

        def _on_file(filepath: str, count: int) -> None:
            nonlocal file_count
            file_count = count
            if progress_callback:
                progress_callback(filepath, count)

        chunks = ingester.ingest_directory(
            directory, progress_callback=_on_file
        )

        added = 0
        for chunk in chunks:
            if self._embedder:
                try:
                    chunk.embedding = await self._embedder.embed(chunk.content)
                except Exception:
                    chunk.embedding = None

            self._index[chunk.id] = chunk
            if chunk.embedding:
                self._embeddings[chunk.id] = chunk.embedding

            if chunk.source_file not in self._source_map:
                self._source_map[chunk.source_file] = set()
            self._source_map[chunk.source_file].add(chunk.id)
            added += 1

        self._persist_index()
        return added

    async def ingest_chunks(self, chunks: list[DocumentChunk]) -> int:
        """Directly add pre-built chunks to the knowledge base.

        Useful for programmatic ingestion without file I/O.

        Args:
            chunks: List of DocumentChunk objects.

        Returns:
            Number of chunks added.
        """
        added = 0
        for chunk in chunks:
            if chunk.embedding is None and self._embedder:
                try:
                    chunk.embedding = await self._embedder.embed(chunk.content)
                except Exception:
                    chunk.embedding = None

            self._index[chunk.id] = chunk
            if chunk.embedding:
                self._embeddings[chunk.id] = chunk.embedding

            if chunk.source_file not in self._source_map:
                self._source_map[chunk.source_file] = set()
            self._source_map[chunk.source_file].add(chunk.id)
            added += 1

        self._persist_index()
        return added

    def seed_documents(
        self,
        docs: list[str],
        source_prefix: str = "seed",
    ) -> int:
        """Add embedded seed documents synchronously (no embeddings).

        Used to pre-populate built-in domain knowledge bases. Seeding is
        synchronous because it happens at KB creation time, so chunks are
        indexed *without* embeddings — retrieval falls back to the
        keyword path, which works without an embedder.

        Idempotent: a no-op when the KB already contains chunks, so
        restarts do not duplicate seeds.

        Args:
            docs: Raw document contents to chunk and index.
            source_prefix: Source-file label prefix (``{prefix}:{i}``).

        Returns:
            Number of chunks added (0 if the KB was not empty).
        """
        if self._index:
            return 0

        ingester = DocumentIngester(
            chunk_size=self._chunk_size,
            chunk_overlap=self._chunk_overlap,
        )

        added = 0
        for i, content in enumerate(docs):
            source = f"{source_prefix}:{self.domain_id}:{i}"
            for chunk in ingester.chunk_document(content, source):
                self._index[chunk.id] = chunk
                if chunk.source_file not in self._source_map:
                    self._source_map[chunk.source_file] = set()
                self._source_map[chunk.source_file].add(chunk.id)
                added += 1

        if added:
            self._persist_index()
        return added

    # ------------------------------------------------------------------ #
    # Removal & Refresh
    # ------------------------------------------------------------------ #
    def remove_source(self, source_file: str) -> int:
        """Remove all chunks belonging to a source file.

        Args:
            source_file: Source file path.

        Returns:
            Number of chunks removed.

        Note:
            AC-7.13: Document and all its chunks removed from index.
        """
        chunk_ids = self._source_map.pop(source_file, set())
        for cid in chunk_ids:
            self._index.pop(cid, None)
            self._embeddings.pop(cid, None)

        if chunk_ids:
            self._persist_index()
        return len(chunk_ids)

    def remove_chunk(self, chunk_id: str) -> bool:
        """Remove a single chunk by ID.

        Returns:
            True if removed, False if not found.
        """
        chunk = self._index.pop(chunk_id, None)
        if chunk is None:
            return False

        self._embeddings.pop(chunk_id, None)

        # Update source map
        if chunk.source_file in self._source_map:
            self._source_map[chunk.source_file].discard(chunk_id)
            if not self._source_map[chunk.source_file]:
                del self._source_map[chunk.source_file]

        self._persist_index()
        return True

    async def refresh(
        self,
        source_paths: Optional[list[str]] = None,
    ) -> dict[str, int]:
        """Refresh index: re-ingest changed files only (incremental).

        Compares file modification times and re-indexes only files
        that have been modified since last indexing.

        Directory entries in ``source_paths`` are expanded recursively;
        only files with extensions supported by ``DocumentIngester``
        are considered.

        Args:
            source_paths: Files/dirs to check. If None, checks all
                          existing sources.

        Returns:
            Dict with ``{"reindexed": n, "unchanged": n}``.

        Note:
            AC-7.14: Only changed chunks get new embeddings.
        """
        result = {"reindexed": 0, "unchanged": 0}

        # If no source paths given, use existing sources
        check_paths = source_paths or list(self._source_map.keys())

        # Expand directory entries into their supported files (P4 fix —
        # previously directory source_paths were silently skipped).
        file_paths: list[str] = []
        for src in check_paths:
            path = Path(src)
            if path.is_dir():
                for f in sorted(path.glob("**/*")):
                    if (
                        f.is_file()
                        and f.suffix in DocumentIngester.SUPPORTED_EXTENSIONS
                    ):
                        file_paths.append(str(f))
            else:
                file_paths.append(src)

        # Load stored timestamps once (M9: previously meta.json was re-read
        # per file and never written back, so changed files were re-ingested
        # on every refresh call).
        stored_meta = self.base_path / "meta.json"
        timestamps: dict[str, str] = {}
        if stored_meta.exists():
            try:
                timestamps = json.loads(
                    stored_meta.read_text(encoding="utf-8")
                ).get("timestamps", {})
            except (json.JSONDecodeError, OSError) as e:
                logger.warning("Could not read KB meta.json: %s", e)
                timestamps = {}

        meta_dirty = False  # whether we need to persist updated timestamps

        for src in file_paths:
            path = Path(src)
            if not path.exists():
                logger.debug("Source %s no longer exists, removing", src)
                result["reindexed"] += self.remove_source(src)
                timestamps.pop(src, None)
                meta_dirty = True
                continue

            current_mtime = str(path.stat().st_mtime)
            if timestamps.get(src, "") == current_mtime:
                result["unchanged"] += 1
                continue

            # Re-ingest, then record the new mtime so the file is not
            # re-ingested on the next refresh.
            self.remove_source(src)
            count = await self.ingest(src)
            result["reindexed"] += count
            timestamps[src] = current_mtime
            meta_dirty = True

        # Persist updated timestamps (M9).
        if meta_dirty:
            try:
                stored_meta.parent.mkdir(parents=True, exist_ok=True)
                stored_meta.write_text(
                    json.dumps({"timestamps": timestamps}),
                    encoding="utf-8",
                )
            except OSError as e:
                logger.warning("Could not write KB meta.json: %s", e)

        return result

    # ------------------------------------------------------------------ #
    # Query & Retrieval
    # ------------------------------------------------------------------ #

    async def query(
        self,
        query: str,
        top_k: int = 5,
        min_score: float = 0.5,
        keyword_boost: bool = True,
    ) -> list[tuple[DocumentChunk, float]]:
        """Query the knowledge base for relevant chunks.

        Uses embedding cosine similarity for semantic retrieval.
        Optionally boosts with keyword overlap for hybrid retrieval.

        Args:
            query: Search query.
            top_k: Maximum number of results.
            min_score: Minimum cosine similarity threshold.
            keyword_boost: If True, combine semantic + keyword scores.

        Returns:
            List of (chunk, score) tuples sorted by score descending.

        Note:
            AC-7.7: Retrieval with 1000 docs returns in <200ms (excluding
            embedding API time).
            AC-7.8: ``min_score`` threshold filters low-relevance results.
            AC-7.10: Hybrid retrieval combines keyword + semantic signals.
        """
        if not self._index:
            return []

        # Get query embedding
        query_emb = None
        if self._embedder:
            try:
                query_emb = await self._embedder.embed(query)
            except Exception as e:
                logger.debug("Query embedding failed: %s", e)

        query_lower = query.lower()
        query_terms = set(query_lower.split())

        scored: list[tuple[float, DocumentChunk]] = []

        for chunk_id, chunk in self._index.items():
            score = 0.0

            # Semantic score
            emb = self._embeddings.get(chunk_id)
            if query_emb and emb:
                sem_score = self._cosine_similarity(query_emb, emb)
                score = sem_score

            # Keyword boost
            if keyword_boost and query_terms:
                chunk_lower = chunk.content.lower()
                chunk_terms = set(chunk_lower.split())
                overlap = len(query_terms & chunk_terms)
                if overlap > 0:
                    kw_score = overlap / len(query_terms)
                    # Boost: combine with semantic if available, else standalone
                    if query_emb and emb:
                        score = score * 0.7 + kw_score * 0.3
                    else:
                        score = max(score, kw_score)

            if score >= min_score:
                scored.append((score, chunk))

        # Sort by score descending
        scored.sort(key=lambda x: x[0], reverse=True)

        # Deduplicate near-identical chunks (AC-7.9)
        results = self._deduplicate(scored, top_k)

        return results

    async def augment_prompt(
        self,
        query: str,
        max_chunks: int = 3,
        min_score: float = 0.5,
    ) -> str:
        """Augment a query with relevant knowledge base context.

        Args:
            query: The user query to augment.
            max_chunks: Maximum chunks to include.
            min_score: Minimum relevance threshold.

        Returns:
            A formatted context string, or empty string if no results.
        """
        results = await self.query(
            query, top_k=max_chunks, min_score=min_score
        )
        if not results:
            return ""

        context_parts: list[str] = []
        for chunk, score in results:
            source = Path(chunk.source_file).name if chunk.source_file else "unknown"
            context_parts.append(
                f"[Source: {source} (relevance: {score:.2f})]\n{chunk.content}"
            )

        return "\n\n---\n".join(context_parts)

    # ------------------------------------------------------------------ #
    # Persistence
    # ------------------------------------------------------------------ #

    def _persist_index(self) -> None:
        """Save index to disk as JSON."""
        index_path = self.base_path / "index.json"
        data = []
        order = []

        for chunk_id, chunk in self._index.items():
            data.append({
                "id": chunk.id,
                "content": chunk.content,
                "metadata": dict(chunk.metadata),
                "source_file": chunk.source_file,
                "chunk_index": chunk.chunk_index,
                "embedding": chunk.embedding or self._embeddings.get(chunk_id),
            })
            order.append(chunk_id)

        index_path.write_text(
            json.dumps(data, ensure_ascii=False),
            encoding="utf-8",
        )

        # Save source map
        source_map_path = self.base_path / "source_map.json"
        source_map_serializable = {
            k: sorted(list(v)) for k, v in self._source_map.items()
        }
        source_map_path.write_text(
            json.dumps(source_map_serializable, ensure_ascii=False),
            encoding="utf-8",
        )

    def _load_index(self) -> None:
        """Load index from disk if available."""
        index_path = self.base_path / "index.json"
        source_map_path = self.base_path / "source_map.json"

        if not index_path.exists():
            return

        try:
            data = json.loads(index_path.read_text(encoding="utf-8"))
        except Exception as e:
            logger.warning("Failed to load KB index for %s: %s", self.domain_id, e)
            return

        for item in data:
            chunk = DocumentChunk(
                id=item["id"],
                content=item["content"],
                metadata=item.get("metadata", {}),
                source_file=item.get("source_file", ""),
                chunk_index=item.get("chunk_index", 0),
            )
            emb = item.get("embedding")
            if emb:
                chunk.embedding = emb
                self._embeddings[item["id"]] = emb

            self._index[item["id"]] = chunk

        # Load source map
        if source_map_path.exists():
            try:
                raw = json.loads(source_map_path.read_text(encoding="utf-8"))
                self._source_map = {k: set(v) for k, v in raw.items()}
            except Exception:
                self._source_map = {}

        # Rebuild source map if missing
        if not self._source_map:
            for chunk in self._index.values():
                if chunk.source_file not in self._source_map:
                    self._source_map[chunk.source_file] = set()
                self._source_map[chunk.source_file].add(chunk.id)

    # ------------------------------------------------------------------ #
    # Utility
    # ------------------------------------------------------------------ #

    def _deduplicate(
        self,
        scored: list[tuple[float, DocumentChunk]],
        top_k: int,
    ) -> list[tuple[DocumentChunk, float]]:
        """Deduplicate near-identical chunks.

        Chunks with 90%+ content overlap (by Jaccard on word sets)
        are considered duplicates; only the highest-scoring is kept.

        Note:
            AC-7.9: Near-identical documents → only highest-scoring returned.
        """
        if not scored:
            return []

        results: list[tuple[DocumentChunk, float]] = []
        seen_word_sets: list[set[str]] = []

        for score, chunk in scored:
            chunk_words = set(chunk.content.lower().split())

            is_dup = False
            for seen in seen_word_sets:
                # Jaccard similarity
                if not chunk_words or not seen:
                    continue
                intersection = len(chunk_words & seen)
                union = len(chunk_words | seen)
                if union > 0 and intersection / union >= 0.90:
                    is_dup = True
                    break

            if not is_dup:
                results.append((chunk, score))
                seen_word_sets.append(chunk_words)

            if len(results) >= top_k:
                break

        return results

    @staticmethod
    def _cosine_similarity(a: list[float], b: list[float]) -> float:
        """Cosine similarity between two vectors (pure Python)."""
        if not a or not b or len(a) != len(b):
            return 0.0

        dot = 0.0
        norm_a = 0.0
        norm_b = 0.0
        for i in range(len(a)):
            dot += a[i] * b[i]
            norm_a += a[i] * a[i]
            norm_b += b[i] * b[i]

        if norm_a == 0.0 or norm_b == 0.0:
            return 0.0

        return dot / (math.sqrt(norm_a) * math.sqrt(norm_b))
