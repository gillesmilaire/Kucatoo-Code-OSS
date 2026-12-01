"""Nested Markdown TODO documents with stable ids and atomic checkoffs."""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

_TASK_RE = re.compile(r"^(\s*)[-*+]\s+\[([ xX])\]\s+(.+?)(\r\n|\n|\r|$)")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")


@dataclass
class TodoItem:
    item_id: str
    line_index: int
    text: str
    checked: bool = False
    parent_id: str | None = None
    children: list[str] = field(default_factory=list)

    @property
    def leaf(self) -> bool:
        return not self.children


class TodoDocument:
    """A checkbox document whose non-task text and line endings stay intact."""

    def __init__(self, lines: list[str], items: list[TodoItem]):
        self._lines = lines
        self.items = items
        self._by_id = {item.item_id: item for item in items}

    @classmethod
    def parse(cls, text: str) -> "TodoDocument":
        lines = text.splitlines(keepends=True)
        items: list[TodoItem] = []
        stack: list[TodoItem] = []
        counters: list[int] = []
        in_fence = False
        for index, line in enumerate(lines):
            if _FENCE_RE.match(line):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            match = _TASK_RE.match(line)
            if not match:
                continue
            indent = len(match.group(1).expandtabs(4))
            while stack and _indent_of(lines[stack[-1].line_index]) >= indent:
                stack.pop()
            depth = len(stack)
            counters = counters[:depth + 1]
            if len(counters) <= depth:
                counters.append(0)
            counters[depth] += 1
            item_id = ".".join(str(n) for n in counters)
            parent = stack[-1] if stack else None
            item = TodoItem(
                item_id=item_id,
                line_index=index,
                text=match.group(3).strip(),
                checked=match.group(2).lower() == "x",
                parent_id=parent.item_id if parent else None,
            )
            if parent is not None:
                parent.children.append(item_id)
            items.append(item)
            stack.append(item)
        return cls(lines, items)

    @classmethod
    def load(cls, path: str | Path) -> "TodoDocument":
        text = Path(path).read_text(encoding="utf-8", newline="")
        return cls.parse(text)

    @classmethod
    def contains_tasks(cls, text: str) -> bool:
        return bool(cls.parse(text).items)

    @property
    def leaves(self) -> list[TodoItem]:
        return [item for item in self.items if item.leaf]

    def get(self, item_id: str) -> TodoItem:
        return self._by_id[item_id]

    def next_incomplete(self) -> TodoItem | None:
        return next((item for item in self.leaves if not item.checked), None)

    @property
    def all_complete(self) -> bool:
        leaves = self.leaves
        return bool(leaves) and all(item.checked for item in leaves)

    def _set_checked(self, item: TodoItem) -> None:
        line = self._lines[item.line_index]
        match = _TASK_RE.match(line)
        if match is None:  # pragma: no cover - parser invariants
            raise ValueError(f"TODO line changed unexpectedly: {item.item_id}")
        marker_at = line.find("[", match.start(2) - 1)
        self._lines[item.line_index] = (
            line[:marker_at] + "[x]" + line[marker_at + 3:]
        )
        item.checked = True

    def mark_complete(self, item_id: str) -> None:
        """Check one leaf and any ancestors whose children are all complete."""
        item = self.get(item_id)
        if not item.leaf:
            raise ValueError("only leaf TODO items can be checked directly")
        self._set_checked(item)
        parent_id = item.parent_id
        while parent_id:
            parent = self.get(parent_id)
            if not all(self.get(child).checked for child in parent.children):
                break
            self._set_checked(parent)
            parent_id = parent.parent_id

    def split_leaf(
        self, item_id: str, child_texts: list[str]
    ) -> list[TodoItem]:
        """Insert unchecked children below one unchecked leaf, atomically in memory."""
        item = self.get(item_id)
        if not item.leaf:
            raise ValueError("only leaf TODO items can be split")
        if item.checked:
            raise ValueError("a completed TODO item cannot be split")
        raw_texts = list(child_texts)
        texts = [" ".join(str(text).split()) for text in raw_texts]
        if not 2 <= len(texts) <= 6:
            raise ValueError("a TODO split must contain 2–6 children")
        if any(not text or len(text) > 400 for text in texts):
            raise ValueError("each split child must contain 1–400 characters")

        line = self._lines[item.line_index]
        match = _TASK_RE.match(line)
        if match is None:  # pragma: no cover - parser invariants
            raise ValueError(f"TODO line changed unexpectedly: {item_id}")
        ending = match.group(4) or "\n"
        if not match.group(4):
            self._lines[item.line_index] = line + ending
        children = [
            f"{match.group(1)}  - [ ] {text}{ending}" for text in texts
        ]
        self._lines[item.line_index + 1:item.line_index + 1] = children

        reparsed = self.parse(self.to_markdown())
        self._lines = reparsed._lines
        self.items = reparsed.items
        self._by_id = reparsed._by_id
        return [self.get(f"{item_id}.{index}") for index in range(1, len(texts) + 1)]

    def to_markdown(self) -> str:
        return "".join(self._lines)

    def save(self, path: str | Path) -> None:
        """Atomically replace the source document without changing line endings."""
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        handle = tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="", dir=target.parent,
            prefix=target.name + ".", suffix=".tmp", delete=False,
        )
        temporary = Path(handle.name)
        try:
            with handle:
                handle.write(self.to_markdown())
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
        finally:
            if temporary.exists():
                temporary.unlink()


def _indent_of(line: str) -> int:
    return len((line[:len(line) - len(line.lstrip())]).expandtabs(4))
