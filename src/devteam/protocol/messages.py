"""Inter-agent message envelope and decision-log entries (plan §5).

Rules enforced here (§5.2):
1. Agents never talk to each other directly: one side of every message is the
   orchestrator.
2. Payloads are validated Pydantic models (use :meth:`Message.create`).
3. ``FEEDBACK`` messages carry what failed, evidence and the expected change.
"""

import builtins
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Self, TypeVar
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, field_validator, model_validator

from devteam.protocol.artifacts import ArtifactRef, ProtocolModel

M = TypeVar("M", bound=BaseModel)


class AgentName(StrEnum):
    ORCHESTRATOR = "orchestrator"
    ANALYST = "analyst"
    ARCHITECT = "architect"
    DEVELOPER = "developer"
    TESTER = "tester"
    SECURITY = "security"
    DEVOPS = "devops"
    EVALUATOR = "evaluator"


class MessageType(StrEnum):
    TASK = "task"
    RESULT = "result"
    FEEDBACK = "feedback"
    QUESTION = "question"
    ESCALATION = "escalation"


class MessageSeverity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    BLOCKING = "blocking"


def utc_now() -> datetime:
    return datetime.now(UTC)


class FeedbackPayload(ProtocolModel):
    """Mandatory payload of a ``FEEDBACK`` message (§5.2 rule 3)."""

    what_failed: str = Field(min_length=1)
    evidence: str = Field(min_length=1, description="Log, trace or finding excerpt")
    expected_change: str = Field(min_length=1)
    affected_files: list[str] = Field(default_factory=list)
    requirement_ids: list[str] = Field(default_factory=list)


class Message(ProtocolModel):
    """Envelope of every message exchanged through the orchestrator."""

    id: UUID = Field(default_factory=uuid4)
    run_id: UUID
    timestamp: datetime = Field(default_factory=utc_now)
    sender: AgentName
    recipient: AgentName
    type: MessageType
    iteration: int = Field(default=0, ge=0, description="Loop counter for this edge")
    payload: dict[str, Any] = Field(default_factory=dict)
    artifact_refs: list[str] = Field(default_factory=list)
    reason: str | None = None
    severity: MessageSeverity | None = None

    @field_validator("artifact_refs")
    @classmethod
    def _valid_refs(cls, refs: list[str]) -> list[str]:
        return [str(ArtifactRef.parse(r)) for r in refs]

    @field_validator("timestamp")
    @classmethod
    def _aware(cls, ts: datetime) -> datetime:
        return ts if ts.tzinfo else ts.replace(tzinfo=UTC)

    @model_validator(mode="after")
    def _protocol_rules(self) -> Self:
        if self.sender == self.recipient:
            raise ValueError("sender and recipient must differ")
        if AgentName.ORCHESTRATOR not in {self.sender, self.recipient}:
            raise ValueError(
                "agents never message each other directly; one side must be the orchestrator",
            )
        if self.type == MessageType.FEEDBACK:
            if not self.reason:
                raise ValueError("FEEDBACK messages require a reason")
            FeedbackPayload.model_validate(self.payload)
        return self

    @classmethod
    def create(  # noqa: PLR0913 - keyword-only constructor mirroring the envelope
        cls,
        *,
        run_id: UUID,
        sender: AgentName,
        recipient: AgentName,
        type: MessageType,  # noqa: A002 - mirrors the envelope field name
        payload: BaseModel | None = None,
        artifact_refs: list[ArtifactRef | str] | None = None,
        **kwargs: Any,
    ) -> Self:
        """Build a message from a typed payload model (never a raw dict)."""
        return cls(
            run_id=run_id,
            sender=sender,
            recipient=recipient,
            type=type,
            payload=payload.model_dump(mode="json") if payload is not None else {},
            artifact_refs=[str(r) for r in artifact_refs or []],
            **kwargs,
        )

    def payload_as(self, model: builtins.type[M]) -> M:
        """Validate and return the payload as the given model."""
        return model.model_validate(self.payload)


class DecisionCategory(StrEnum):
    ASSUMPTION = "assumption"
    DESIGN = "design"
    REJECTED_OPTION = "rejected_option"
    LOOP_TRIGGER = "loop_trigger"
    ESCALATION = "escalation"
    OTHER = "other"


class Decision(ProtocolModel):
    """Entry of the decision log: assumptions, choices and why loops happened."""

    run_id: UUID
    agent: AgentName
    category: DecisionCategory
    summary: str = Field(min_length=1)
    rationale: str = ""
    artifact_refs: list[str] = Field(default_factory=list)
    timestamp: datetime = Field(default_factory=utc_now)

    @field_validator("artifact_refs")
    @classmethod
    def _valid_refs(cls, refs: list[str]) -> list[str]:
        return [str(ArtifactRef.parse(r)) for r in refs]
