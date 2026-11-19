"""Graph state definitions for the LangGraph orchestrator (plan §7).

The state tracks:
- Run ID and raw user request
- Curated context / extra options (BaxBench constraints, reference OpenAPI...)
- References to latest versioned artifacts in shared memory
- Per-edge iteration counters and total loop count
- Pending feedback payload for the next agent
- Current run status and execution history
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any, TypedDict

from devteam.memory.store import RunStatus

if TYPE_CHECKING:
    from uuid import UUID


class GraphState(TypedDict, total=False):
    """The central state dictionary passed between nodes in the LangGraph graph."""

    run_id: str
    request_text: str
    clarifications: list[str]
    extra: dict[str, Any]
    artifacts: dict[str, str]
    iterations: dict[str, int]
    total_loops: int
    tokens_used: int
    start_time: float
    current_agent: str | None
    pending_feedback: dict[str, Any] | None
    affected_files: list[str]
    status: str
    errors: list[str]
    history: list[str]
    next_node: str | None


def initial_state(
    run_id: UUID | str,
    request_text: str,
    *,
    clarifications: list[str] | None = None,
    extra: dict[str, Any] | None = None,
) -> GraphState:
    """Create a pristine initial GraphState for a new run."""
    return GraphState(
        run_id=str(run_id),
        request_text=request_text,
        clarifications=list(clarifications or []),
        extra=dict(extra or {}),
        artifacts={},
        iterations={},
        total_loops=0,
        tokens_used=0,
        start_time=time.monotonic(),
        current_agent=None,
        pending_feedback=None,
        affected_files=[],
        status=RunStatus.RUNNING.value,
        errors=[],
        history=[],
        next_node=None,
    )
