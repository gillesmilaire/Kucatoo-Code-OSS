"""
Data Transfer Objects for the Memory Systems (Phase 4).

Defines the core data structures used across all memory tiers:
  - MemoryTier: Enum for the three tiers + AUTO routing
  - MemoryItem: A single memory entry with metadata
  - MemoryQuery: Query parameters for memory retrieval
  - cosine_similarity: Pure-Python vector similarity (no numpy dependency)
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Optional


# ================================================================
# Enums
# ================================================================

class MemoryTier(str, Enum):
    """The three memory tiers modeled on human cognition.

    AUTO is a special value used by the MemoryManager to indicate that
    the item should be routed to all relevant tiers based on importance.
    """

    STM = "stm"   # Short-Term Memory (in-memory ring buffer)
    MTM = "mtm"   # Medium-Term Memory (SQLite + embeddings)
    LTM = "ltm"   # Long-Term Memory (vector DB + summarization)
    AUTO = "auto"  # Route to all relevant tiers based on importance


# ================================================================
# Admission lifecycle (verification-gated admission)
# ================================================================

# Admission status values for MemoryItem.admission. Backward compatible:
# everything written before this field existed (and every legacy row that
# deserializes without it) is "committed". Only explicitly requested
# candidates start uncommitted.
ADMISSION_COMMITTED = "committed"
ADMISSION_CANDIDATE = "candidate"

# ================================================================
# DTOs
# ================================================================


@dataclass
class MemoryItem:
    """A single memory entry with metadata.

    Attributes:
        id:          Unique identifier (auto-generated).
        content:     The memory content text.
        metadata:    Free-form metadata dict.
        timestamp:   When the memory was created.
        importance:  0.0 (trivial) to 1.0 (critical).
        embedding:   Pre-computed embedding vector (optional).
        agent_id:    Agent that created this memory.
        session_id:  Session scope.
        user_id:     User scope.
        access_count: Number of times this item has been retrieved.
        admission:   Verification-gated admission status:
                     "committed" (retrievable by default) or
                     "candidate" (excluded from recall until committed).
    """

    id: str = field(
        default_factory=lambda: f"mem_{uuid.uuid4().hex[:12]}"
    )
    content: str = ""
    metadata: dict = field(default_factory=dict)
    timestamp: datetime = field(default_factory=datetime.now)
    importance: float = 0.5
    embedding: Optional[list[float]] = None
    agent_id: str = ""
    session_id: str = ""
    user_id: str = ""
    access_count: int = 0
    admission: str = ADMISSION_COMMITTED
    # Transient search-time relevance score (cosine similarity on the
    # semantic paths in MTM/LTM). -1 = unscored (keyword/recency match).
    # Set by the stores during search, consumed by MemoryManager.recall's
    # cross-tier rerank; deliberately NOT persisted in to_dict().
    score: float = -1.0

    def to_dict(self) -> dict:
        """Serialize to JSON-compatible dict."""
        return {
            "id": self.id,
            "content": self.content,
            "metadata": dict(self.metadata),
            "timestamp": self.timestamp.isoformat(),
            "importance": self.importance,
            "agent_id": self.agent_id,
            "session_id": self.session_id,
            "user_id": self.user_id,
            "access_count": self.access_count,
            "admission": self.admission,
        }

    @classmethod
    def from_dict(cls, d: dict) -> MemoryItem:
        """Deserialize from dict."""
        ts = d.get("timestamp")
        if isinstance(ts, str):
            try:
                ts = datetime.fromisoformat(ts)
            except (ValueError, TypeError):
                ts = datetime.now()
        elif not isinstance(ts, datetime):
            ts = datetime.now()

        return cls(
            id=d.get("id", f"mem_{uuid.uuid4().hex[:12]}"),
            content=d.get("content", ""),
            metadata=d.get("metadata", {}),
            timestamp=ts,
            importance=d.get("importance", 0.5),
            agent_id=d.get("agent_id", ""),
            session_id=d.get("session_id", ""),
            user_id=d.get("user_id", ""),
            access_count=d.get("access_count", 0),
            # Legacy rows (pre-admission) have no field: they are committed.
            admission=d.get("admission", ADMISSION_COMMITTED),
        )


@dataclass
class MemoryQuery:
    """Query parameters for memory retrieval.

    Attributes:
        text:           Semantic search text (empty = return recent/important).
        top_k:          Maximum results to return.
        min_importance: Filter out items below this importance.
        agent_id:       Filter by agent.
        session_id:     Filter by session.
        user_id:        Filter by user.
        start_time:     Filter items after this time.
        end_time:       Filter items before this time.
        tags:           Filter by metadata tags.
        include_candidates: Include uncommitted (candidate) memories.
            Admin views only; prompt-injection paths keep the default False.
    """

    text: str = ""
    top_k: int = 5
    min_importance: float = 0.0
    agent_id: Optional[str] = None
    session_id: Optional[str] = None
    user_id: Optional[str] = None
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    tags: Optional[list[str]] = None
    include_candidates: bool = False


# ================================================================
# Utility Functions
# ================================================================

# Minimum cosine similarity for semantic search results (MTM/LTM).
# Below this cutoff a hit is treated as unrelated noise, so "no relevant
# memories" (an empty result) is a valid answer to an unrelated query.
DEFAULT_MIN_SIMILARITY = 0.30


def cosine_similarity(a: list[float], b: list[float]) -> float:
    """Compute cosine similarity between two vectors (pure Python).

    Uses no external dependencies (numpy-free) for portability.
    Sufficient performance for 384–1536 dimensional vectors.
    """
    if not a or not b or len(a) != len(b):
        return 0.0

    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for x, y in zip(a, b):
        dot += x * y
        norm_a += x * x
        norm_b += y * y

    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0

    return dot / (norm_a ** 0.5 * norm_b ** 0.5)


def estimate_tokens(text: str) -> int:
    """Estimate the token count of ``text``.

    Uses ``tiktoken`` (cl100k_base encoding) when available for an accurate
    count — the same tokenizer family most OpenAI-compatible providers use.
    Falls back to a ~4-chars-per-token heuristic when tiktoken isn't
    installed, so the app still functions in minimal environments.
    """
    if not text:
        return 1
    enc = _get_tiktoken()
    if enc is not None:
        try:
            return max(1, len(enc.encode(text)))
        except Exception:
            pass  # fall through to heuristic
    return max(1, len(text) // 4)


# Module-level cache so we only resolve the encoder once. ``None`` means
# tiktoken is unavailable and we've settled on the heuristic permanently.
_tiktoken_enc = None
_tiktoken_resolved = False


def _get_tiktoken():
    """Return a cached tiktoken encoder, or None if tiktoken is unavailable."""
    global _tiktoken_enc, _tiktoken_resolved
    if not _tiktoken_resolved:
        _tiktoken_resolved = True
        try:
            import tiktoken
            _tiktoken_enc = tiktoken.get_encoding("cl100k_base")
        except Exception:
            _tiktoken_enc = None
    return _tiktoken_enc
