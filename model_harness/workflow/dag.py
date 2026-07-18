"""
DAG Builder — dependency graph construction and topological sort.

Responsibilities:
  1. Build an adjacency list from WFStep.depends_on
  2. Validate that all referenced dependency IDs exist
  3. Topological sort using Kahn's algorithm (level-grouped)
  4. Cycle detection with clear error messages

This is the DAG correctness layer — it does NOT execute anything.
"""

from __future__ import annotations

import logging
from typing import Optional

from model_harness.workflow.dtos import WFStep

logger = logging.getLogger(__name__)


class DAGError(Exception):
    """Raised when the DAG has structural problems (missing deps, cycles)."""

    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(f"[{code}] {message}")


class DAGBuilder:
    """Builds and validates dependency graphs for workflow steps.

    Usage:
        builder = DAGBuilder()
        dag = builder.build(steps)
        levels = builder.topological_sort(dag)
    """

    @staticmethod
    def build(steps: list[WFStep]) -> dict[str, list[str]]:
        """Build an adjacency list from workflow step dependencies.

        Returns a dict mapping each step id to its list of dependency step ids.
        Raises DAGError if a step references a non-existent dependency.
        """
        # Collect all step ids, detecting duplicates (M11): previously a
        # duplicate id was silently deduped/overwritten, producing a graph
        # with merged/wrong dependencies. Fail loudly instead.
        seen_ids: set[str] = set()
        for s in steps:
            if s.id in seen_ids:
                raise DAGError(
                    code="DUPLICATE_STEP_ID",
                    message=(
                        f"Duplicate step id '{s.id}'. Step ids must be "
                        f"unique within a workflow."
                    ),
                )
            seen_ids.add(s.id)
        step_ids = seen_ids

        dag: dict[str, list[str]] = {}
        for step in steps:
            # Validate dependencies exist
            for dep in step.depends_on:
                if dep not in step_ids:
                    raise DAGError(
                        code="MISSING_DEPENDENCY",
                        message=(
                            f"Step '{step.id}' depends on '{dep}', "
                            f"but no step with id '{dep}' exists. "
                            f"Available steps: {sorted(step_ids)}"
                        ),
                    )
            dag[step.id] = list(step.depends_on)

        logger.debug("DAG built with %d nodes", len(dag))
        return dag

    @staticmethod
    def topological_sort(
        dag: dict[str, list[str]],
    ) -> list[list[str]]:
        """Topological sort using Kahn's algorithm, producing level groups.

        Each "level" is a list of step IDs whose dependencies are all in
        earlier levels. Steps within the same level can execute in parallel.

        Returns:
            List of levels (each a list of step IDs).

        Raises:
            DAGError: If a cycle is detected.
        """
        # Build reverse adjacency (successors) and in-degree map
        in_degree: dict[str, int] = {node: 0 for node in dag}
        successors: dict[str, list[str]] = {node: [] for node in dag}

        for node, deps in dag.items():
            in_degree[node] = len(deps)
            for dep in deps:
                if dep in successors:
                    successors[dep].append(node)

        levels: list[list[str]] = []
        # Nodes with no dependencies form the first level
        queue = sorted([n for n, d in in_degree.items() if d == 0])
        processed = 0

        while queue:
            levels.append(list(queue))
            next_queue: list[str] = []

            for node in queue:
                for succ in successors[node]:
                    in_degree[succ] -= 1
                    if in_degree[succ] == 0:
                        next_queue.append(succ)
                processed += 1

            next_queue.sort()
            queue = next_queue

        # Cycle detection
        if processed != len(dag):
            unprocessed = sorted([n for n, d in in_degree.items() if d > 0])
            # Build a readable cycle path
            cycle_path = DAGBuilder._find_cycle_path(dag, unprocessed)
            raise DAGError(
                code="CYCLE_DETECTED",
                message=(
                    f"Cycle detected in workflow DAG. "
                    f"Nodes in cycle: {' -> '.join(cycle_path) if cycle_path else ' -> '.join(unprocessed)}"
                ),
            )

        logger.debug(
            "Topological sort produced %d levels for %d nodes",
            len(levels), len(dag),
        )
        return levels

    @staticmethod
    def _find_cycle_path(
        dag: dict[str, list[str]],
        suspect_nodes: list[str],
    ) -> list[str]:
        """Attempt to find a readable cycle path among suspect nodes."""
        if not suspect_nodes:
            return []

        visited: set[str] = set()
        path: list[str] = []

        def dfs(node: str) -> Optional[list[str]]:
            if node in path:
                idx = path.index(node)
                return path[idx:] + [node]
            if node in visited:
                return None
            visited.add(node)
            path.append(node)
            for dep in dag.get(node, []):
                if dep in suspect_nodes or dep in visited:
                    result = dfs(dep)
                    if result:
                        return result
            path.pop()
            return None

        for start in suspect_nodes:
            visited.clear()
            path.clear()
            result = dfs(start)
            if result:
                return result

        return suspect_nodes

    @staticmethod
    def validate(steps: list[WFStep]) -> list[list[str]]:
        """Build DAG + topological sort in one call.

        Returns the execution levels if valid.
        Raises DAGError on any structural problem.
        """
        dag = DAGBuilder.build(steps)
        return DAGBuilder.topological_sort(dag)
