"""Tests for devteam.protocol.messages."""

from __future__ import annotations

from datetime import datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError

from devteam.protocol.artifacts import ArtifactKind, ArtifactRef, Specification
from devteam.protocol.messages import (
    AgentName,
    Decision,
    DecisionCategory,
    FeedbackPayload,
    Message,
    MessageSeverity,
    MessageType,
)

FEEDBACK = FeedbackPayload(
    what_failed="test_create_student failed",
    evidence="AssertionError: 500 != 201",
    expected_change="Return 201 on valid payload",
    affected_files=["app/main.py"],
)


class TestMessage:
    def test_create_with_typed_payload(self, sample_spec: Specification) -> None:
        msg = Message.create(
            run_id=uuid4(),
            sender=AgentName.ANALYST,
            recipient=AgentName.ORCHESTRATOR,
            type=MessageType.RESULT,
            payload=sample_spec,
            artifact_refs=[ArtifactRef(kind=ArtifactKind.SPECIFICATION, version=1)],
        )
        assert msg.artifact_refs == ["specification@v1"]
        assert msg.payload_as(Specification) == sample_spec
        assert msg.timestamp.tzinfo is not None

    def test_json_roundtrip(self) -> None:
        msg = Message.create(
            run_id=uuid4(),
            sender=AgentName.ORCHESTRATOR,
            recipient=AgentName.DEVELOPER,
            type=MessageType.FEEDBACK,
            payload=FEEDBACK,
            reason="Tests failing",
            severity=MessageSeverity.BLOCKING,
            iteration=2,
        )
        assert Message.model_validate_json(msg.model_dump_json()) == msg

    def test_agents_cannot_talk_directly(self) -> None:
        with pytest.raises(ValidationError, match="orchestrator"):
            Message(
                run_id=uuid4(),
                sender=AgentName.TESTER,
                recipient=AgentName.DEVELOPER,
                type=MessageType.FEEDBACK,
            )

    def test_sender_differs_from_recipient(self) -> None:
        with pytest.raises(ValidationError, match="differ"):
            Message(
                run_id=uuid4(),
                sender=AgentName.ORCHESTRATOR,
                recipient=AgentName.ORCHESTRATOR,
                type=MessageType.TASK,
            )

    def test_feedback_requires_reason(self) -> None:
        with pytest.raises(ValidationError, match="reason"):
            Message.create(
                run_id=uuid4(),
                sender=AgentName.ORCHESTRATOR,
                recipient=AgentName.DEVELOPER,
                type=MessageType.FEEDBACK,
                payload=FEEDBACK,
            )

    def test_feedback_requires_structured_payload(self) -> None:
        with pytest.raises(ValidationError):
            Message(
                run_id=uuid4(),
                sender=AgentName.ORCHESTRATOR,
                recipient=AgentName.DEVELOPER,
                type=MessageType.FEEDBACK,
                reason="r",
                payload={"what_failed": "x"},
            )

    def test_invalid_artifact_ref(self) -> None:
        with pytest.raises(ValidationError):
            Message(
                run_id=uuid4(),
                sender=AgentName.ORCHESTRATOR,
                recipient=AgentName.ANALYST,
                type=MessageType.TASK,
                artifact_refs=["spec"],
            )

    def test_negative_iteration(self) -> None:
        with pytest.raises(ValidationError):
            Message(
                run_id=uuid4(),
                sender=AgentName.ORCHESTRATOR,
                recipient=AgentName.ANALYST,
                type=MessageType.TASK,
                iteration=-1,
            )

    def test_naive_timestamp_made_aware(self) -> None:
        msg = Message(
            run_id=uuid4(),
            sender=AgentName.ORCHESTRATOR,
            recipient=AgentName.ANALYST,
            type=MessageType.TASK,
            timestamp=datetime(2026, 1, 1),  # noqa: DTZ001
        )
        assert msg.timestamp.tzinfo is not None


class TestDecision:
    def test_roundtrip(self) -> None:
        d = Decision(
            run_id=uuid4(),
            agent=AgentName.ANALYST,
            category=DecisionCategory.ASSUMPTION,
            summary="Use SQLite",
            artifact_refs=["specification@v1"],
        )
        assert Decision.model_validate_json(d.model_dump_json()) == d
