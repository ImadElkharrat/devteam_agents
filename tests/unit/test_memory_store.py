"""Tests for devteam.memory.store."""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

import pytest

from devteam.memory.store import (
    ArtifactNotFoundError,
    MemoryStore,
    RunNotFoundError,
    RunStatus,
)
from devteam.protocol.artifacts import ArtifactKind, Design, Specification, UserRequest
from devteam.protocol.messages import (
    AgentName,
    Decision,
    DecisionCategory,
    FeedbackPayload,
    Message,
    MessageType,
)

if TYPE_CHECKING:
    from pathlib import Path


class TestRuns:
    def test_create_and_get(self, store: MemoryStore, run_id: UUID) -> None:
        info = store.get_run(run_id)
        assert info.request == "Create a student management API"
        assert info.status == RunStatus.RUNNING

    def test_status_update(self, store: MemoryStore, run_id: UUID) -> None:
        store.set_run_status(run_id, RunStatus.COMPLETED)
        assert store.get_run(run_id).status == RunStatus.COMPLETED

    def test_unknown_run(self, store: MemoryStore) -> None:
        with pytest.raises(RunNotFoundError):
            store.get_run(uuid4())
        with pytest.raises(RunNotFoundError):
            store.put_artifact(uuid4(), UserRequest(text="x"), AgentName.ORCHESTRATOR)

    def test_list_runs(self, store: MemoryStore, run_id: UUID) -> None:
        other = store.create_run("other")
        assert [r.run_id for r in store.list_runs()] == [run_id, other]

    def test_persistence_across_instances(self, tmp_path: Path) -> None:
        db = tmp_path / "m.db"
        rid = MemoryStore(db).create_run("persist me")
        assert MemoryStore(db).get_run(rid).request == "persist me"


class TestArtifactVersioning:
    def test_versions_increment(
        self,
        store: MemoryStore,
        run_id: UUID,
        sample_spec: Specification,
    ) -> None:
        r1 = store.put_artifact(run_id, sample_spec, AgentName.ANALYST)
        spec_v2 = sample_spec.model_copy(update={"summary": "Revised"})
        r2 = store.put_artifact(run_id, spec_v2, AgentName.ANALYST)

        assert str(r1) == "specification@v1"
        assert str(r2) == "specification@v2"
        assert store.latest(run_id, Specification) == spec_v2
        assert store.get_artifact(run_id, "specification@v1").artifact == sample_spec
        assert [s.ref.version for s in store.list_versions(run_id, ArtifactKind.SPECIFICATION)] == [
            1,
            2,
        ]

    def test_versions_independent_per_kind_and_run(
        self,
        store: MemoryStore,
        run_id: UUID,
        sample_spec: Specification,
        sample_design: Design,
    ) -> None:
        store.put_artifact(run_id, sample_spec, AgentName.ANALYST)
        assert str(store.put_artifact(run_id, sample_design, AgentName.ARCHITECT)) == "design@v1"
        other = store.create_run("other")
        assert str(store.put_artifact(other, sample_spec, AgentName.ANALYST)) == "specification@v1"
        assert set(store.latest_refs(run_id)) == {ArtifactKind.SPECIFICATION, ArtifactKind.DESIGN}

    def test_get_latest_returns_typed_metadata(
        self,
        store: MemoryStore,
        run_id: UUID,
        sample_design: Design,
    ) -> None:
        assert store.get_latest(run_id, ArtifactKind.DESIGN) is None
        store.put_artifact(run_id, sample_design, AgentName.ARCHITECT)
        stored = store.get_latest(run_id, Design)
        assert stored is not None
        assert isinstance(stored.artifact, Design)
        assert stored.created_by == AgentName.ARCHITECT
        assert stored.model_dump(mode="json")["artifact"]["architecture_style"] == "layered"

    def test_missing_version(self, store: MemoryStore, run_id: UUID) -> None:
        with pytest.raises(ArtifactNotFoundError):
            store.get_artifact(run_id, "design@v3")

    def test_artifacts_are_immutable_in_db(
        self,
        store: MemoryStore,
        run_id: UUID,
        sample_spec: Specification,
    ) -> None:
        store.put_artifact(run_id, sample_spec, AgentName.ANALYST)
        conn = sqlite3.connect(store.db_path)
        try:
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                conn.execute("UPDATE artifacts SET content = '{}'")
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                conn.execute("DELETE FROM artifacts")
        finally:
            conn.close()

    def test_concurrent_writes_get_distinct_versions(
        self,
        store: MemoryStore,
        run_id: UUID,
    ) -> None:
        def put(i: int) -> int:
            ref = store.put_artifact(run_id, UserRequest(text=f"r{i}"), AgentName.ORCHESTRATOR)
            return ref.version

        with ThreadPoolExecutor(max_workers=4) as pool:
            versions = sorted(pool.map(put, range(10)))
        assert versions == list(range(1, 11))


class TestMessagesAndDecisions:
    def _feedback(self, run_id: UUID) -> Message:
        return Message.create(
            run_id=run_id,
            sender=AgentName.ORCHESTRATOR,
            recipient=AgentName.DEVELOPER,
            type=MessageType.FEEDBACK,
            reason="tests failed",
            iteration=1,
            payload=FeedbackPayload(what_failed="t", evidence="e", expected_change="c"),
        )

    def test_message_log(self, store: MemoryStore, run_id: UUID) -> None:
        task = Message(
            run_id=run_id,
            sender=AgentName.ORCHESTRATOR,
            recipient=AgentName.ANALYST,
            type=MessageType.TASK,
        )
        fb = self._feedback(run_id)
        store.log_message(task)
        store.log_message(fb)
        assert store.get_messages(run_id) == [task, fb]
        assert store.get_messages(run_id, recipient=AgentName.DEVELOPER) == [fb]
        assert store.get_messages(run_id, sender=AgentName.ANALYST) == []

    def test_decision_log(self, store: MemoryStore, run_id: UUID) -> None:
        d1 = Decision(
            run_id=run_id,
            agent=AgentName.ANALYST,
            category=DecisionCategory.ASSUMPTION,
            summary="Email is unique",
        )
        d2 = Decision(
            run_id=run_id,
            agent=AgentName.ORCHESTRATOR,
            category=DecisionCategory.LOOP_TRIGGER,
            summary="Tester → Developer",
            rationale="2 failing tests",
        )
        assert store.log_decision(d1) < store.log_decision(d2)
        assert store.get_decisions(run_id) == [d1, d2]
        assert store.get_decisions(run_id, agent=AgentName.ANALYST) == [d1]

    def test_history_is_chronological(
        self,
        store: MemoryStore,
        run_id: UUID,
        sample_spec: Specification,
    ) -> None:
        store.put_artifact(run_id, sample_spec, AgentName.ANALYST)
        store.log_decision(
            Decision(
                run_id=run_id,
                agent=AgentName.ANALYST,
                category=DecisionCategory.ASSUMPTION,
                summary="a",
            ),
        )
        store.log_message(self._feedback(run_id))

        history = store.history(run_id)
        assert [e.event for e in history] == ["artifact", "decision", "message"]
        assert history == sorted(history, key=lambda e: e.timestamp)
        assert "specification@v1" in store.export_history_json(run_id)
