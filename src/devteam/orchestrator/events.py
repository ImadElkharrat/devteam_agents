"""Structured event stream for orchestrator progress and loop observability (plan §7).

Emits events consumed by CLI, UI, or tests:
- ``run_started`` / ``run_completed``
- ``agent_started`` / ``agent_finished``
- ``feedback_sent``
- ``loop_exhausted``
- ``budget_exceeded``
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from devteam.protocol.messages import AgentName


class EventType(StrEnum):
    RUN_STARTED = "run_started"
    AGENT_STARTED = "agent_started"
    AGENT_FINISHED = "agent_finished"
    FEEDBACK_SENT = "feedback_sent"
    LOOP_EXHAUSTED = "loop_exhausted"
    BUDGET_EXCEEDED = "budget_exceeded"
    RUN_COMPLETED = "run_completed"


def utc_now() -> datetime:
    return datetime.now(UTC)


class OrchestratorEvent(BaseModel):
    """A structured event emitted during orchestrator execution."""

    model_config = ConfigDict(frozen=True)

    event_type: EventType
    run_id: UUID
    timestamp: datetime = Field(default_factory=utc_now)
    agent: AgentName | None = None
    message: str = ""
    data: dict[str, Any] = Field(default_factory=dict)


EventHandler = Callable[[OrchestratorEvent], None]


class EventEmitter:
    """Manages event subscribers and dispatches events synchronously."""

    def __init__(self) -> None:
        self._handlers: list[EventHandler] = []
        self._history: list[OrchestratorEvent] = []

    def subscribe(self, handler: EventHandler) -> Callable[[], None]:
        """Register an event handler. Returns an unsubscribe callback."""
        self._handlers.append(handler)

        def unsubscribe() -> None:
            if handler in self._handlers:
                self._handlers.remove(handler)

        return unsubscribe

    def emit(self, event: OrchestratorEvent) -> None:
        """Record and dispatch an event to all subscribers."""
        self._history.append(event)
        for handler in list(self._handlers):
            with contextlib.suppress(Exception):
                handler(event)

    @property
    def history(self) -> list[OrchestratorEvent]:
        """All emitted events in chronological order."""
        return list(self._history)

    def clear(self) -> None:
        """Clear recorded event history."""
        self._history.clear()
