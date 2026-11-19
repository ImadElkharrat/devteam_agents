"""Budget control and iteration counters for the orchestrator (plan §3.2 and §7).

Safeguards against infinite loops:
- Per-edge iteration cap (default 3 iterations per backward edge).
- Global loop cap (default 10 total loops across all edges).
- Global token cap (optional, default 500,000 tokens).
- Global wall-clock time limit (optional, default 1800 seconds).

Exceeding any safeguard causes a graceful stop with an explanation and escalation.
"""

from __future__ import annotations

import time
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

DEFAULT_MAX_EDGE_ITERATIONS = 3
DEFAULT_MAX_TOTAL_LOOPS = 10
DEFAULT_MAX_TOKENS = 500_000
DEFAULT_MAX_WALL_TIME_SECONDS = 1800.0


class BudgetConfig(BaseModel):
    """Configuration for orchestrator iteration caps and budget safeguards."""

    model_config = ConfigDict(frozen=True)

    max_edge_iterations: int = Field(
        default=DEFAULT_MAX_EDGE_ITERATIONS,
        ge=1,
        description="Maximum retry loops per backward edge",
    )
    max_total_loops: int = Field(
        default=DEFAULT_MAX_TOTAL_LOOPS,
        ge=1,
        description="Maximum total backward loops across all edges",
    )
    max_tokens: int | None = Field(
        default=DEFAULT_MAX_TOKENS,
        ge=1,
        description="Global token limit across all agent calls",
    )
    max_wall_time_seconds: float | None = Field(
        default=DEFAULT_MAX_WALL_TIME_SECONDS,
        gt=0.0,
        description="Maximum execution time in seconds",
    )


class BudgetTracker:
    """Tracks resource and loop consumption during an orchestrator run."""

    def __init__(self, config: BudgetConfig | None = None) -> None:
        self.config = config or BudgetConfig()
        self.start_time: float = time.monotonic()
        self.tokens_used: int = 0
        self.total_loops: int = 0
        self.edge_iterations: dict[str, int] = {}

    def record_tokens(self, count: int) -> None:
        """Record tokens consumed by an agent or LLM call."""
        if count > 0:
            self.tokens_used += count

    def record_loop(self, edge: str) -> int:
        """Record an iteration for a backward edge. Returns the new count for this edge."""
        self.total_loops += 1
        current = self.edge_iterations.get(edge, 0) + 1
        self.edge_iterations[edge] = current
        return current

    def get_edge_iterations(self, edge: str) -> int:
        """Get iteration count for a specific edge."""
        return self.edge_iterations.get(edge, 0)

    def elapsed_seconds(self) -> float:
        """Wall-clock seconds elapsed since start."""
        return time.monotonic() - self.start_time

    def is_exhausted(self, edge: str | None = None) -> tuple[bool, str | None]:
        """Check whether any safeguard limit is exhausted.

        Args:
            edge: If provided, also check if this specific backward edge has reached
                  its iteration cap.

        Returns:
            (True, reason) if exhausted, (False, None) otherwise.
        """
        # 1. Edge-specific iteration cap
        if edge is not None:
            count = self.get_edge_iterations(edge)
            if count >= self.config.max_edge_iterations:
                msg = (
                    f"Edge '{edge}' reached iteration cap "
                    f"({count}/{self.config.max_edge_iterations})"
                )
                return True, msg

        # 2. Total loops cap
        if self.total_loops >= self.config.max_total_loops:
            return (
                True,
                f"Global loop cap reached ({self.total_loops}/{self.config.max_total_loops})",
            )

        # 3. Token budget
        if self.config.max_tokens is not None and self.tokens_used >= self.config.max_tokens:
            return (
                True,
                f"Token budget exceeded ({self.tokens_used}/{self.config.max_tokens})",
            )

        # 4. Wall-clock time
        if self.config.max_wall_time_seconds is not None:
            elapsed = self.elapsed_seconds()
            if elapsed >= self.config.max_wall_time_seconds:
                return (
                    True,
                    f"Wall-clock timeout ({elapsed:.1f}s >= {self.config.max_wall_time_seconds}s)",
                )

        return False, None

    def summary(self) -> dict[str, Any]:
        """Summary dict of current budget usage."""
        return {
            "tokens_used": self.tokens_used,
            "total_loops": self.total_loops,
            "edge_iterations": dict(self.edge_iterations),
            "elapsed_seconds": round(self.elapsed_seconds(), 2),
        }
