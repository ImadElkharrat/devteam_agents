"""Unit tests for the LangGraph orchestrator components (plan §6 & §7)."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING
from uuid import uuid4

from langgraph.graph import END

from devteam.memory.store import MemoryStore, RunStatus
from devteam.orchestrator.budget import BudgetConfig, BudgetTracker
from devteam.orchestrator.events import EventEmitter, EventType, OrchestratorEvent
from devteam.orchestrator.router import (
    EDGE_ARCHITECT_ANALYST,
    EDGE_DEVELOPER_ARCHITECT,
    EDGE_DEVOPS_DEVELOPER,
    EDGE_SECURITY_ARCHITECT,
    EDGE_SECURITY_DEVELOPER,
    EDGE_TESTER_ANALYST,
    EDGE_TESTER_DEVELOPER,
    route_analyst,
    route_architect,
    route_developer,
    route_devops,
    route_security,
    route_tester,
)
from devteam.orchestrator.state import initial_state
from devteam.protocol.artifacts import (
    AcceptanceCriterion,
    DeploymentPackage,
    FailureClassification,
    FindingScope,
    FindingSource,
    FunctionalRequirement,
    SecurityFinding,
    SecurityReport,
    Severity,
    Specification,
    TestCaseResult,
    TestOutcome,
    TestReport,
)
from devteam.protocol.messages import (
    AgentName,
    DecisionCategory,
    MessageType,
)

if TYPE_CHECKING:
    from pathlib import Path


# ---------------------------------------------------------------------------
# Budget tests
# ---------------------------------------------------------------------------


class TestBudgetTracker:
    def test_default_config_and_recording(self) -> None:
        tracker = BudgetTracker()
        assert tracker.tokens_used == 0
        assert tracker.total_loops == 0

        tracker.record_tokens(1500)
        assert tracker.tokens_used == 1500

        count = tracker.record_loop(EDGE_TESTER_DEVELOPER)
        assert count == 1
        assert tracker.get_edge_iterations(EDGE_TESTER_DEVELOPER) == 1
        assert tracker.total_loops == 1

        summary = tracker.summary()
        assert summary["tokens_used"] == 1500
        assert summary["total_loops"] == 1
        assert summary["edge_iterations"][EDGE_TESTER_DEVELOPER] == 1

    def test_edge_iteration_exhaustion(self) -> None:
        cfg = BudgetConfig(max_edge_iterations=2)
        tracker = BudgetTracker(cfg)

        exhausted, reason = tracker.is_exhausted(EDGE_DEVELOPER_ARCHITECT)
        assert not exhausted
        assert reason is None

        tracker.record_loop(EDGE_DEVELOPER_ARCHITECT)
        tracker.record_loop(EDGE_DEVELOPER_ARCHITECT)

        exhausted, reason = tracker.is_exhausted(EDGE_DEVELOPER_ARCHITECT)
        assert exhausted
        assert "reached iteration cap" in str(reason)

    def test_global_loop_exhaustion(self) -> None:
        cfg = BudgetConfig(max_edge_iterations=5, max_total_loops=2)
        tracker = BudgetTracker(cfg)

        tracker.record_loop(EDGE_ARCHITECT_ANALYST)
        tracker.record_loop(EDGE_SECURITY_DEVELOPER)

        exhausted, reason = tracker.is_exhausted()
        assert exhausted
        assert "Global loop cap reached" in str(reason)

    def test_token_budget_exhaustion(self) -> None:
        cfg = BudgetConfig(max_tokens=1000)
        tracker = BudgetTracker(cfg)

        tracker.record_tokens(1001)
        exhausted, reason = tracker.is_exhausted()
        assert exhausted
        assert "Token budget exceeded" in str(reason)

    def test_wall_time_exhaustion(self) -> None:
        cfg = BudgetConfig(max_wall_time_seconds=0.001)
        tracker = BudgetTracker(cfg)

        time.sleep(0.01)

        exhausted, reason = tracker.is_exhausted()
        assert exhausted
        assert "Wall-clock timeout" in str(reason)


# ---------------------------------------------------------------------------
# Event tests
# ---------------------------------------------------------------------------


class TestEventEmitter:
    def test_emit_and_subscribe(self) -> None:
        emitter = EventEmitter()
        received: list[OrchestratorEvent] = []

        unsub = emitter.subscribe(received.append)

        run_id = uuid4()
        event = OrchestratorEvent(
            event_type=EventType.RUN_STARTED,
            run_id=run_id,
            agent=AgentName.ORCHESTRATOR,
            message="Test run started",
        )
        emitter.emit(event)

        assert len(received) == 1
        assert received[0].event_type == EventType.RUN_STARTED
        assert len(emitter.history) == 1

        # Test unsubscribe
        unsub()
        emitter.emit(event)
        assert len(received) == 1
        assert len(emitter.history) == 2

    def test_listener_exception_suppression(self) -> None:
        emitter = EventEmitter()
        called: list[str] = []

        def failing_handler(evt: OrchestratorEvent) -> None:
            raise RuntimeError("Handler failed")

        emitter.subscribe(failing_handler)
        emitter.subscribe(lambda evt: called.append(evt.message))

        event = OrchestratorEvent(
            event_type=EventType.AGENT_STARTED,
            run_id=uuid4(),
            agent=AgentName.ANALYST,
            message="Started",
        )
        emitter.emit(event)

        assert called == ["Started"]
        assert len(emitter.history) == 1


# ---------------------------------------------------------------------------
# State tests
# ---------------------------------------------------------------------------


class TestGraphState:
    def test_initial_state_defaults(self) -> None:
        run_id = uuid4()
        state = initial_state(
            run_id=run_id,
            request_text="Build an API",
            clarifications=["Use sqlite"],
            extra={"port": 8000},
        )
        assert state["run_id"] == str(run_id)
        assert state["request_text"] == "Build an API"
        assert state["clarifications"] == ["Use sqlite"]
        assert state["extra"] == {"port": 8000}
        assert state["status"] == RunStatus.RUNNING.value
        assert state["total_loops"] == 0
        assert state["iterations"] == {}
        assert state["artifacts"] == {}
        assert state["history"] == []


# ---------------------------------------------------------------------------
# Router unit tests
# ---------------------------------------------------------------------------


def _dummy_spec(open_questions: list[str] | None = None) -> Specification:
    return Specification(
        title="Student API",
        summary="A simple student management API",
        functional_requirements=[
            FunctionalRequirement(
                id="FR-001",
                title="Create student",
                description="Allows creating a student",
                acceptance_criteria=[
                    AcceptanceCriterion(
                        given="Valid payload",
                        when="POST /students",
                        then="201 Created",
                    ),
                ],
            ),
        ],
        open_questions=list(open_questions or []),
    )


class TestRouter:
    def test_route_analyst(self) -> None:
        state = initial_state(uuid4(), "test")
        assert route_analyst(state) == AgentName.ARCHITECT.value

        state["status"] = RunStatus.PARTIAL.value
        assert route_analyst(state) == END

    def test_route_architect_clean(self, tmp_path: Path) -> None:
        store = MemoryStore(tmp_path / "mem.db")
        run_id = store.create_run("req")
        store.put_artifact(run_id, _dummy_spec(), AgentName.ANALYST)

        state = initial_state(run_id, "req")
        tracker = BudgetTracker()
        nxt = route_architect(state, store, tracker)
        assert nxt == AgentName.DEVELOPER.value

    def test_route_architect_open_questions_triggers_loop(self, tmp_path: Path) -> None:
        store = MemoryStore(tmp_path / "mem.db")
        run_id = store.create_run("req")
        store.put_artifact(run_id, _dummy_spec(open_questions=["What DB?"]), AgentName.ANALYST)

        state = initial_state(run_id, "req")
        tracker = BudgetTracker()
        events = EventEmitter()

        nxt = route_architect(state, store, tracker, events)
        assert nxt == AgentName.ANALYST.value
        assert state["iterations"][EDGE_ARCHITECT_ANALYST] == 1
        assert state["pending_feedback"] is not None
        assert "What DB?" in state["pending_feedback"]["evidence"]

        # Verify decision and message logged in store
        decisions = store.get_decisions(run_id)
        assert any(d.category == DecisionCategory.LOOP_TRIGGER for d in decisions)
        messages = store.get_messages(run_id)
        assert any(m.type == MessageType.FEEDBACK for m in messages)

    def test_route_architect_exhaustion(self, tmp_path: Path) -> None:
        store = MemoryStore(tmp_path / "mem.db")
        run_id = store.create_run("req")
        store.put_artifact(run_id, _dummy_spec(open_questions=["What DB?"]), AgentName.ANALYST)

        state = initial_state(run_id, "req")
        tracker = BudgetTracker(BudgetConfig(max_edge_iterations=1))
        tracker.record_loop(EDGE_ARCHITECT_ANALYST)  # already at limit 1

        nxt = route_architect(state, store, tracker)
        assert nxt == END
        assert state["status"] == RunStatus.PARTIAL.value
        decisions = store.get_decisions(run_id)
        assert any(d.category == DecisionCategory.ESCALATION for d in decisions)

    def test_route_developer_clean(self, tmp_path: Path) -> None:
        store = MemoryStore(tmp_path / "mem.db")
        run_id = store.create_run("req")
        state = initial_state(run_id, "req")
        tracker = BudgetTracker()

        nxt = route_developer(state, store, tracker)
        assert nxt == AgentName.TESTER.value

    def test_route_developer_error_triggers_loop(self, tmp_path: Path) -> None:
        store = MemoryStore(tmp_path / "mem.db")
        run_id = store.create_run("req")
        state = initial_state(
            run_id, "req", extra={"developer_error": "Missing dependency 'httpx'"}
        )
        tracker = BudgetTracker()

        nxt = route_developer(state, store, tracker)
        assert nxt == AgentName.ARCHITECT.value
        assert state["iterations"][EDGE_DEVELOPER_ARCHITECT] == 1

    def test_route_tester_green(self, tmp_path: Path) -> None:
        store = MemoryStore(tmp_path / "mem.db")
        run_id = store.create_run("req")
        report = TestReport(
            results=[
                TestCaseResult(name="test_1", outcome=TestOutcome.PASSED),
            ],
            coverage_percent=90.0,
            coverage_threshold=80.0,
        )
        store.put_artifact(run_id, report, AgentName.TESTER)

        state = initial_state(run_id, "req")
        tracker = BudgetTracker()
        nxt = route_tester(state, store, tracker)
        assert nxt == AgentName.SECURITY.value

    def test_route_tester_code_bug_failure(self, tmp_path: Path) -> None:
        store = MemoryStore(tmp_path / "mem.db")
        run_id = store.create_run("req")
        report = TestReport(
            results=[
                TestCaseResult(
                    name="test_create",
                    outcome=TestOutcome.FAILED,
                    trace="AssertionError: 404 != 201",
                    classification=FailureClassification.CODE_BUG,
                    requirement_ids=["FR-001"],
                ),
            ],
            coverage_percent=70.0,
            coverage_threshold=80.0,
        )
        store.put_artifact(run_id, report, AgentName.TESTER)

        state = initial_state(run_id, "req", extra={"test_affected_files": ["app/routes.py"]})
        tracker = BudgetTracker()

        nxt = route_tester(state, store, tracker)
        assert nxt == AgentName.DEVELOPER.value
        assert state["iterations"][EDGE_TESTER_DEVELOPER] == 1
        assert state["affected_files"] == ["app/routes.py"]

    def test_route_tester_spec_gap_failure(self, tmp_path: Path) -> None:
        store = MemoryStore(tmp_path / "mem.db")
        run_id = store.create_run("req")
        report = TestReport(
            results=[
                TestCaseResult(
                    name="test_unspecified_route",
                    outcome=TestOutcome.FAILED,
                    trace="Missing spec for /export endpoint",
                    classification=FailureClassification.SPEC_GAP,
                ),
            ],
            coverage_percent=85.0,
            coverage_threshold=80.0,
        )
        store.put_artifact(run_id, report, AgentName.TESTER)

        state = initial_state(run_id, "req")
        tracker = BudgetTracker()

        nxt = route_tester(state, store, tracker)
        assert nxt == AgentName.ANALYST.value
        assert state["iterations"][EDGE_TESTER_ANALYST] == 1

    def test_route_security_pass(self, tmp_path: Path) -> None:
        store = MemoryStore(tmp_path / "mem.db")
        run_id = store.create_run("req")
        report = SecurityReport(findings=[], verdict="pass")
        store.put_artifact(run_id, report, AgentName.SECURITY)

        state = initial_state(run_id, "req")
        tracker = BudgetTracker()
        nxt = route_security(state, store, tracker)
        assert nxt == AgentName.DEVOPS.value

    def test_route_security_code_finding(self, tmp_path: Path) -> None:
        store = MemoryStore(tmp_path / "mem.db")
        run_id = store.create_run("req")
        report = SecurityReport(
            findings=[
                SecurityFinding(
                    id="SEC-001",
                    title="SQL Injection",
                    severity=Severity.HIGH,
                    source=FindingSource.BANDIT,
                    cwe="CWE-89",
                    file="app/crud.py",
                    line=42,
                    scope=FindingScope.CODE,
                ),
            ],
            verdict="fail",
        )
        store.put_artifact(run_id, report, AgentName.SECURITY)

        state = initial_state(run_id, "req")
        tracker = BudgetTracker()
        nxt = route_security(state, store, tracker)
        assert nxt == AgentName.DEVELOPER.value
        assert state["iterations"][EDGE_SECURITY_DEVELOPER] == 1
        assert "app/crud.py" in state["affected_files"]

    def test_route_security_design_finding(self, tmp_path: Path) -> None:
        store = MemoryStore(tmp_path / "mem.db")
        run_id = store.create_run("req")
        report = SecurityReport(
            findings=[
                SecurityFinding(
                    id="SEC-002",
                    title="Missing Authorization Check",
                    severity=Severity.HIGH,
                    source=FindingSource.LLM_REVIEW,
                    cwe="CWE-284",
                    file="app/main.py",
                    line=10,
                    scope=FindingScope.DESIGN,
                ),
            ],
            verdict="fail",
        )
        store.put_artifact(run_id, report, AgentName.SECURITY)

        state = initial_state(run_id, "req")
        tracker = BudgetTracker()
        nxt = route_security(state, store, tracker)
        assert nxt == AgentName.ARCHITECT.value
        assert state["iterations"][EDGE_SECURITY_ARCHITECT] == 1

    def test_route_devops_pass(self, tmp_path: Path) -> None:
        store = MemoryStore(tmp_path / "mem.db")
        run_id = store.create_run("req")
        pkg = DeploymentPackage(
            files=["Dockerfile", "docker-compose.yml"],
            build_succeeded=True,
            smoke_test_passed=True,
        )
        store.put_artifact(run_id, pkg, AgentName.DEVOPS)

        state = initial_state(run_id, "req")
        tracker = BudgetTracker()
        events = EventEmitter()
        nxt = route_devops(state, store, tracker, events)
        assert nxt == END
        assert state["status"] == RunStatus.COMPLETED.value
        assert any(e.event_type == EventType.RUN_COMPLETED for e in events.history)

    def test_route_devops_failure(self, tmp_path: Path) -> None:
        store = MemoryStore(tmp_path / "mem.db")
        run_id = store.create_run("req")
        pkg = DeploymentPackage(
            files=["Dockerfile"],
            build_succeeded=False,
            build_log_excerpt="ModuleNotFoundError: No module named 'uvicorn'",
        )
        store.put_artifact(run_id, pkg, AgentName.DEVOPS)

        state = initial_state(run_id, "req")
        tracker = BudgetTracker()
        nxt = route_devops(state, store, tracker)
        assert nxt == AgentName.DEVELOPER.value
        assert state["iterations"][EDGE_DEVOPS_DEVELOPER] == 1
