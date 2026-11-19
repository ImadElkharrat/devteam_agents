"""Integration tests verifying all orchestrator backward edges and safeguards (§3.2 & §7).

Acceptance criteria (§9 Phase 6):
- Each backward edge is triggered and resolved in at least one automated test.
- 1. Architect -> Analyst (ambiguity/open questions)
- 2. Developer -> Architect (design gap / DeveloperError)
- 3. Tester -> Developer (code bug / test failure)
- 4. Tester -> Analyst (spec gap)
- 5. Security -> Developer (code vulnerability CWE-89)
- 6. Security -> Architect (design flaw CWE-284)
- 7. DevOps -> Developer (build failure)
- Loop exhaustion ends gracefully with partial deliverables.
- Global budget control terminates gracefully when caps are reached.
- SQLite checkpointing persists state across steps.
- Event stream records all lifecycle events.
"""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING, Any
from uuid import UUID

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver

from devteam.agents.base import AgentContext, AgentResult, BaseAgent
from devteam.agents.developer import DeveloperError
from devteam.memory.store import MemoryStore, RunStatus
from devteam.orchestrator.budget import BudgetConfig
from devteam.orchestrator.events import EventEmitter, EventType
from devteam.orchestrator.graph import Orchestrator
from devteam.orchestrator.router import (
    EDGE_ARCHITECT_ANALYST,
    EDGE_DEVELOPER_ARCHITECT,
    EDGE_DEVOPS_DEVELOPER,
    EDGE_SECURITY_ARCHITECT,
    EDGE_SECURITY_DEVELOPER,
    EDGE_TESTER_ANALYST,
    EDGE_TESTER_DEVELOPER,
)
from devteam.protocol.artifacts import (
    AcceptanceCriterion,
    Artifact,
    CodeBundle,
    Dependency,
    DeploymentPackage,
    Design,
    Endpoint,
    FailureClassification,
    FileAction,
    FileChange,
    FileSpec,
    FindingScope,
    FindingSource,
    FunctionalRequirement,
    SecurityControl,
    SecurityFinding,
    SecurityReport,
    Severity,
    Specification,
    TestCaseResult,
    TestOutcome,
    TestReport,
)
from devteam.protocol.messages import AgentName, DecisionCategory, MessageType

if TYPE_CHECKING:
    from pathlib import Path


# ---------------------------------------------------------------------------
# Test helpers & Artifact builders
# ---------------------------------------------------------------------------


def _make_spec(
    open_questions: list[str] | None = None,
    req_ids: list[str] | None = None,
) -> Specification:
    ids = req_ids or ["FR-001"]
    return Specification(
        title="Student API",
        summary="API for student management",
        functional_requirements=[
            FunctionalRequirement(
                id=rid,
                title=f"Feature {rid}",
                description=f"Description for {rid}",
                acceptance_criteria=[
                    AcceptanceCriterion(given="A", when="B", then="C"),
                ],
            )
            for rid in ids
        ],
        open_questions=list(open_questions or []),
    )


def _make_design(
    dependencies: list[Dependency] | None = None,
    controls: list[SecurityControl] | None = None,
) -> Design:
    deps = dependencies or [Dependency(name="fastapi", version="0.115.0")]
    return Design(
        architecture_style="Layered",
        file_manifest=[
            FileSpec(path="app/main.py", purpose="FastAPI entrypoint", requirement_ids=["FR-001"]),
            FileSpec(path="app/crud.py", purpose="CRUD operations", requirement_ids=["FR-001"]),
        ],
        api_contract=[
            Endpoint(
                method="GET",
                path="/health",
                summary="Health check",
                status_codes={200: "OK"},
            ),
            Endpoint(
                method="GET",
                path="/students",
                summary="List students",
                status_codes={200: "OK"},
                requirement_ids=["FR-001"],
            ),
        ],
        dependencies=deps,
        security_controls=list(controls or []),
    )


def _make_code_bundle() -> CodeBundle:
    return CodeBundle(
        files=[
            FileChange(
                path="app/main.py",
                action=FileAction.CREATE,
                sha256="a" * 64,
                size_bytes=100,
            ),
        ],
        entrypoint="app.main:app",
    )


def _make_test_report(
    failed: bool = False,
    classification: FailureClassification | None = None,
) -> TestReport:
    if not failed:
        return TestReport(
            results=[
                TestCaseResult(
                    name="test_1",
                    outcome=TestOutcome.PASSED,
                    requirement_ids=["FR-001"],
                ),
            ],
            coverage_percent=85.0,
            coverage_threshold=80.0,
        )
    return TestReport(
        results=[
            TestCaseResult(
                name="test_failing",
                outcome=TestOutcome.FAILED,
                trace="AssertionError: 500 != 200",
                classification=classification,
                requirement_ids=["FR-001"],
            ),
        ],
        coverage_percent=60.0,
        coverage_threshold=80.0,
    )


def _make_security_report(findings: list[SecurityFinding] | None = None) -> SecurityReport:
    f_list = list(findings or [])
    verdict = "fail" if f_list else "pass"
    return SecurityReport(findings=f_list, verdict=verdict)


def _make_devops_package(succeeded: bool = True) -> DeploymentPackage:
    return DeploymentPackage(
        files=["Dockerfile", "docker-compose.yml"],
        build_succeeded=succeeded,
        smoke_test_passed=succeeded,
        build_log_excerpt="Build log excerpt" if not succeeded else "",
    )


class ControlledAgent(BaseAgent):
    """A configurable agent for integration tests that yields pre-set artifacts or raises errors."""

    output_schema = Artifact

    def __init__(
        self,
        name: AgentName,
        memory: MemoryStore,
        responses: Any,
    ) -> None:
        self.name = name
        self.memory = memory
        self.responses = responses
        self.calls = 0
        self.contexts: list[AgentContext] = []

    def _build_user_prompt(self, ctx: AgentContext) -> str:
        return ""

    def run(self, ctx: AgentContext) -> AgentResult:
        self.calls += 1
        self.contexts.append(ctx)

        if callable(self.responses):
            resp = self.responses(self.calls, ctx)
        elif isinstance(self.responses, list):
            idx = min(self.calls - 1, len(self.responses) - 1)
            resp = self.responses[idx]
        else:
            resp = self.responses

        if isinstance(resp, Exception):
            raise resp

        ref = self.memory.put_artifact(ctx.run_id, resp, self.name)
        return AgentResult(
            artifact=resp,
            artifact_ref=ref,
            decisions=[f"{self.name.value} produced {resp.kind.value}"],
        )


def _default_agents(memory: MemoryStore) -> dict[AgentName, BaseAgent]:
    return {
        AgentName.ANALYST: ControlledAgent(AgentName.ANALYST, memory, _make_spec()),
        AgentName.ARCHITECT: ControlledAgent(AgentName.ARCHITECT, memory, _make_design()),
        AgentName.DEVELOPER: ControlledAgent(AgentName.DEVELOPER, memory, _make_code_bundle()),
        AgentName.TESTER: ControlledAgent(
            AgentName.TESTER, memory, _make_test_report(failed=False)
        ),
        AgentName.SECURITY: ControlledAgent(AgentName.SECURITY, memory, _make_security_report()),
        AgentName.DEVOPS: ControlledAgent(
            AgentName.DEVOPS, memory, _make_devops_package(succeeded=True)
        ),
    }


# ---------------------------------------------------------------------------
# Integration Tests
# ---------------------------------------------------------------------------


@pytest.mark.integration
class TestOrchestratorFeedbackLoops:
    """Verify each backward edge in §3.2 is triggered and resolved."""

    def test_clean_forward_run(self, tmp_path: Path) -> None:
        """Standard run where every agent passes on the first iteration."""
        memory = MemoryStore(tmp_path / "mem.db")
        agents = _default_agents(memory)
        events = EventEmitter()

        orchestrator = Orchestrator(agents, memory, events=events)
        state = orchestrator.run("Create student management API")

        assert state["status"] == RunStatus.COMPLETED.value
        assert state["total_loops"] == 0
        assert len(state["history"]) == 6
        assert state["history"] == [
            "analyst",
            "architect",
            "developer",
            "tester",
            "security",
            "devops",
        ]
        assert any(e.event_type == EventType.RUN_COMPLETED for e in events.history)

    def test_loop_architect_to_analyst(self, tmp_path: Path) -> None:
        """Loop 1: Architect detects open questions -> Analyst clarifies -> Architect designs."""
        memory = MemoryStore(tmp_path / "mem.db")
        agents = _default_agents(memory)

        # Analyst returns spec with open questions on call 1, clean on call 2
        spec_ambiguous = _make_spec(open_questions=["What database dialect should be used?"])
        spec_clean = _make_spec(open_questions=[])
        agents[AgentName.ANALYST] = ControlledAgent(
            AgentName.ANALYST,
            memory,
            [spec_ambiguous, spec_clean],
        )

        orchestrator = Orchestrator(agents, memory)
        state = orchestrator.run("Create student management API")

        assert state["status"] == RunStatus.COMPLETED.value
        assert state["iterations"][EDGE_ARCHITECT_ANALYST] == 1
        assert agents[AgentName.ANALYST].calls == 2
        assert agents[AgentName.ARCHITECT].calls == 2

        # Verify feedback message was received by Analyst on second call
        analyst_ctx2 = agents[AgentName.ANALYST].contexts[1]
        assert analyst_ctx2.feedback is not None
        assert "What database dialect" in analyst_ctx2.feedback

        # Verify artifacts versioning (spec@v1 then spec@v2)
        run_uuid = UUID(state["run_id"])
        messages = memory.get_messages(run_uuid)
        has_analyst_feedback = any(
            m.type == MessageType.FEEDBACK and m.recipient == AgentName.ANALYST
            for m in messages
        )
        assert has_analyst_feedback

    def test_loop_developer_to_architect(self, tmp_path: Path) -> None:
        """Loop 2: Developer error -> Architect adjusts design -> Developer builds."""
        memory = MemoryStore(tmp_path / "mem.db")
        agents = _default_agents(memory)

        # Developer raises DeveloperError on call 1, succeeds on call 2
        agents[AgentName.DEVELOPER] = ControlledAgent(
            AgentName.DEVELOPER,
            memory,
            [
                DeveloperError("Missing dependency: sqlalchemy", []),
                _make_code_bundle(),
            ],
        )

        orchestrator = Orchestrator(agents, memory)
        state = orchestrator.run("Create student management API")

        assert state["status"] == RunStatus.COMPLETED.value
        assert state["iterations"][EDGE_DEVELOPER_ARCHITECT] == 1
        assert agents[AgentName.ARCHITECT].calls == 2
        assert agents[AgentName.DEVELOPER].calls == 2

        # Verify Architect received Developer's design error feedback
        arch_ctx2 = agents[AgentName.ARCHITECT].contexts[1]
        assert arch_ctx2.feedback is not None
        assert "Missing dependency" in arch_ctx2.feedback

    def test_loop_tester_to_developer(self, tmp_path: Path) -> None:
        """Loop 3: Tester detects code bug -> Developer patches code -> Tester passes."""
        memory = MemoryStore(tmp_path / "mem.db")
        agents = _default_agents(memory)

        # Tester reports code bug failure on call 1, green on call 2
        agents[AgentName.TESTER] = ControlledAgent(
            AgentName.TESTER,
            memory,
            [
                _make_test_report(failed=True, classification=FailureClassification.CODE_BUG),
                _make_test_report(failed=False),
            ],
        )

        orchestrator = Orchestrator(agents, memory)
        state = orchestrator.run("Create student management API")

        assert state["status"] == RunStatus.COMPLETED.value
        assert state["iterations"][EDGE_TESTER_DEVELOPER] == 1
        assert agents[AgentName.DEVELOPER].calls == 2
        assert agents[AgentName.TESTER].calls == 2

        # Verify Developer received the failing test trace and affected files
        dev_ctx2 = agents[AgentName.DEVELOPER].contexts[1]
        assert dev_ctx2.feedback is not None
        assert "500 != 200" in dev_ctx2.feedback

    def test_loop_tester_to_analyst(self, tmp_path: Path) -> None:
        """Loop 4: Tester detects spec gap -> Analyst updates spec -> downstream re-executes."""
        memory = MemoryStore(tmp_path / "mem.db")
        agents = _default_agents(memory)

        # Tester reports spec gap on call 1, green on call 2
        agents[AgentName.TESTER] = ControlledAgent(
            AgentName.TESTER,
            memory,
            [
                _make_test_report(failed=True, classification=FailureClassification.SPEC_GAP),
                _make_test_report(failed=False),
            ],
        )

        orchestrator = Orchestrator(agents, memory)
        state = orchestrator.run("Create student management API")

        assert state["status"] == RunStatus.COMPLETED.value
        assert state["iterations"][EDGE_TESTER_ANALYST] == 1
        assert agents[AgentName.ANALYST].calls == 2
        assert agents[AgentName.ARCHITECT].calls == 2
        assert agents[AgentName.DEVELOPER].calls == 2
        assert agents[AgentName.TESTER].calls == 2

        analyst_ctx2 = agents[AgentName.ANALYST].contexts[1]
        assert analyst_ctx2.feedback is not None
        assert "Specification gap" in analyst_ctx2.feedback

    def test_loop_security_to_developer(self, tmp_path: Path) -> None:
        """Loop 5: Security flags CWE-89 (code scope) -> Developer fixes code -> Security passes."""
        memory = MemoryStore(tmp_path / "mem.db")
        agents = _default_agents(memory)

        finding_sqli = SecurityFinding(
            id="SEC-001",
            title="SQL Injection",
            severity=Severity.HIGH,
            source=FindingSource.BANDIT,
            cwe="CWE-89",
            file="app/crud.py",
            line=35,
            scope=FindingScope.CODE,
        )

        # Security reports CWE-89 on call 1, pass on call 2
        agents[AgentName.SECURITY] = ControlledAgent(
            AgentName.SECURITY,
            memory,
            [
                _make_security_report([finding_sqli]),
                _make_security_report([]),
            ],
        )

        orchestrator = Orchestrator(agents, memory)
        state = orchestrator.run("Create student management API")

        assert state["status"] == RunStatus.COMPLETED.value
        assert state["iterations"][EDGE_SECURITY_DEVELOPER] == 1
        assert agents[AgentName.DEVELOPER].calls == 2
        assert agents[AgentName.SECURITY].calls == 2

        dev_ctx2 = agents[AgentName.DEVELOPER].contexts[1]
        assert dev_ctx2.feedback is not None
        assert "CWE-89" in dev_ctx2.feedback
        assert "app/crud.py" in dev_ctx2.extra.get("affected_files", [])

    def test_loop_security_to_architect(self, tmp_path: Path) -> None:
        """Loop 6: Security design flaw -> Architect adds control -> Security passes."""
        memory = MemoryStore(tmp_path / "mem.db")
        agents = _default_agents(memory)

        finding_design = SecurityFinding(
            id="SEC-002",
            title="Missing Auth Control",
            severity=Severity.HIGH,
            source=FindingSource.LLM_REVIEW,
            cwe="CWE-284",
            file="app/main.py",
            line=20,
            scope=FindingScope.DESIGN,
            description="Admin endpoints lack authentication middleware",
        )

        agents[AgentName.SECURITY] = ControlledAgent(
            AgentName.SECURITY,
            memory,
            [
                _make_security_report([finding_design]),
                _make_security_report([]),
            ],
        )

        orchestrator = Orchestrator(agents, memory)
        state = orchestrator.run("Create student management API")

        assert state["status"] == RunStatus.COMPLETED.value
        assert state["iterations"][EDGE_SECURITY_ARCHITECT] == 1
        assert agents[AgentName.ARCHITECT].calls == 2
        assert agents[AgentName.SECURITY].calls == 2

        arch_ctx2 = agents[AgentName.ARCHITECT].contexts[1]
        assert arch_ctx2.feedback is not None
        assert "CWE-284" in arch_ctx2.feedback

    def test_loop_devops_to_developer(self, tmp_path: Path) -> None:
        """Loop 7: DevOps build fails -> Developer fixes entrypoint -> DevOps passes."""
        memory = MemoryStore(tmp_path / "mem.db")
        agents = _default_agents(memory)

        # DevOps fails build on call 1, succeeds on call 2
        agents[AgentName.DEVOPS] = ControlledAgent(
            AgentName.DEVOPS,
            memory,
            [
                _make_devops_package(succeeded=False),
                _make_devops_package(succeeded=True),
            ],
        )

        orchestrator = Orchestrator(agents, memory)
        state = orchestrator.run("Create student management API")

        assert state["status"] == RunStatus.COMPLETED.value
        assert state["iterations"][EDGE_DEVOPS_DEVELOPER] == 1
        assert agents[AgentName.DEVELOPER].calls == 2
        assert agents[AgentName.DEVOPS].calls == 2

        dev_ctx2 = agents[AgentName.DEVELOPER].contexts[1]
        assert dev_ctx2.feedback is not None
        assert "Docker build or /health smoke test failed" in dev_ctx2.feedback

    def test_loop_exhaustion_stops_gracefully(self, tmp_path: Path) -> None:
        """Loop exhaustion: 3 consecutive failures trigger escalation and graceful termination."""
        memory = MemoryStore(tmp_path / "mem.db")
        agents = _default_agents(memory)
        events = EventEmitter()

        # Tester always fails with code bug
        agents[AgentName.TESTER] = ControlledAgent(
            AgentName.TESTER,
            memory,
            _make_test_report(failed=True, classification=FailureClassification.CODE_BUG),
        )

        budget_cfg = BudgetConfig(max_edge_iterations=3)
        orchestrator = Orchestrator(agents, memory, budget_config=budget_cfg, events=events)
        state = orchestrator.run("Create student management API")

        assert state["status"] == RunStatus.PARTIAL.value
        assert state["iterations"][EDGE_TESTER_DEVELOPER] == 3
        # Developer was called 4 times: 1 initial + 3 retries from tester feedback
        assert agents[AgentName.DEVELOPER].calls == 4
        # Tester was called 4 times: initial failure + 3 retry failures
        assert agents[AgentName.TESTER].calls == 4
        # Security and DevOps never ran
        assert agents[AgentName.SECURITY].calls == 0
        assert agents[AgentName.DEVOPS].calls == 0

        # Verify escalation event and decision in shared memory
        run_uuid = UUID(state["run_id"])
        decisions = memory.get_decisions(run_uuid)
        assert any(d.category == DecisionCategory.ESCALATION for d in decisions)
        assert any(e.event_type == EventType.LOOP_EXHAUSTED for e in events.history)

    def test_global_budget_cap_stops_gracefully(self, tmp_path: Path) -> None:
        """Global loop budget cap reached across multiple edges terminates gracefully."""
        memory = MemoryStore(tmp_path / "mem.db")
        agents = _default_agents(memory)

        # Developer reports error on call 1
        agents[AgentName.DEVELOPER] = ControlledAgent(
            AgentName.DEVELOPER,
            memory,
            [
                DeveloperError("Incomplete design", []),
                _make_code_bundle(),
            ],
        )

        # Tester reports code bug
        agents[AgentName.TESTER] = ControlledAgent(
            AgentName.TESTER,
            memory,
            _make_test_report(failed=True, classification=FailureClassification.CODE_BUG),
        )

        # Global loop cap set to 2
        budget_cfg = BudgetConfig(max_edge_iterations=5, max_total_loops=2)
        orchestrator = Orchestrator(agents, memory, budget_config=budget_cfg)
        state = orchestrator.run("Create student management API")

        assert state["status"] == RunStatus.PARTIAL.value
        assert state["total_loops"] == 2
        run_uuid = UUID(state["run_id"])
        decisions = memory.get_decisions(run_uuid)
        assert any(d.category == DecisionCategory.ESCALATION for d in decisions)

    def test_sqlite_checkpointing(self, tmp_path: Path) -> None:
        """State is persisted to SQLite checkpointer at each step and inspectable."""
        memory = MemoryStore(tmp_path / "mem.db")
        agents = _default_agents(memory)

        conn = sqlite3.connect(tmp_path / "checkpoints.db", check_same_thread=False)
        saver = SqliteSaver(conn)
        saver.setup()

        orchestrator = Orchestrator(agents, memory, checkpointer=saver)
        state = orchestrator.run("Create student management API")

        run_uuid_str = state["run_id"]
        config = {"configurable": {"thread_id": run_uuid_str}}
        checkpoint_tuple = saver.get_tuple(config)

        assert checkpoint_tuple is not None
        assert checkpoint_tuple.checkpoint is not None
        channel_vals = checkpoint_tuple.checkpoint.get("channel_values", {})
        # Verify the checkpointed state contains the run artifacts and completed status
        inner_state = channel_vals.get("__root__", channel_vals)
        assert inner_state.get("status") == RunStatus.COMPLETED.value
        assert "specification" in inner_state.get("artifacts", {})
        assert "deployment_package" in inner_state.get("artifacts", {})
        conn.close()

    def test_event_stream_sequence(self, tmp_path: Path) -> None:
        """Verify the chronological sequence of events emitted during an execution."""
        memory = MemoryStore(tmp_path / "mem.db")
        agents = _default_agents(memory)
        events = EventEmitter()

        orchestrator = Orchestrator(agents, memory, events=events)
        orchestrator.run("Create student management API")

        event_types = [e.event_type for e in events.history]
        assert event_types[0] == EventType.RUN_STARTED
        assert event_types[-1] == EventType.RUN_COMPLETED

        # Check agent start/finish pairs
        agent_starts = [
            e.agent for e in events.history if e.event_type == EventType.AGENT_STARTED
        ]
        agent_finishes = [
            e.agent for e in events.history if e.event_type == EventType.AGENT_FINISHED
        ]
        expected_sequence = [
            AgentName.ANALYST,
            AgentName.ARCHITECT,
            AgentName.DEVELOPER,
            AgentName.TESTER,
            AgentName.SECURITY,
            AgentName.DEVOPS,
        ]
        assert agent_starts == expected_sequence
        assert agent_finishes == expected_sequence
