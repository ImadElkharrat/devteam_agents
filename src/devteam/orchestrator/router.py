"""Conditional edges and backward-loop routing for the orchestrator (plan §3.2).

Enforces §3.2 rules and §5 message protocol:
1. All inter-agent data uses Pydantic models.
2. Messages pass through the orchestrator (Message envelope with FeedbackPayload).
3. Decisions (LOOP_TRIGGER, ESCALATION) are logged in shared memory.
4. Per-edge iteration caps and budget safeguards prevent infinite loops.
5. Loop exhaustion transitions gracefully to partial result with an explanation.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any
from uuid import UUID

from langgraph.graph import END

from devteam.memory.store import RunStatus
from devteam.orchestrator.events import EventType, OrchestratorEvent
from devteam.orchestrator.state import GraphState  # noqa: TC001 - needed by LangGraph get_type_hints
from devteam.protocol.artifacts import (
    DeploymentPackage,
    Design,
    FailureClassification,
    FindingScope,
    SecurityReport,
    Specification,
    TestReport,
)
from devteam.protocol.messages import (
    AgentName,
    Decision,
    DecisionCategory,
    FeedbackPayload,
    Message,
    MessageSeverity,
    MessageType,
)

if TYPE_CHECKING:
    from devteam.memory.store import MemoryStore
    from devteam.orchestrator.budget import BudgetTracker
    from devteam.orchestrator.events import EventEmitter

logger = logging.getLogger(__name__)

# Standard edge names (§3.2)
EDGE_ARCHITECT_ANALYST = "architect->analyst"
EDGE_DEVELOPER_ARCHITECT = "developer->architect"
EDGE_TESTER_DEVELOPER = "tester->developer"
EDGE_TESTER_ANALYST = "tester->analyst"
EDGE_SECURITY_DEVELOPER = "security->developer"
EDGE_SECURITY_ARCHITECT = "security->architect"
EDGE_DEVOPS_DEVELOPER = "devops->developer"


def _handle_backward_edge(  # noqa: PLR0913 - orchestrator routing needs the context
    *,
    edge_name: str,
    from_agent: AgentName,
    to_agent: AgentName,
    reason: str,
    payload: FeedbackPayload,
    state: GraphState,
    memory: MemoryStore,
    budget: BudgetTracker,
    events: EventEmitter | None,
) -> str:
    """Evaluate budget/safeguards, log feedback and decisions, and route backward or to END."""
    run_uuid = UUID(state["run_id"])
    is_exhausted, exhaust_reason = budget.is_exhausted(edge_name)

    if is_exhausted:
        logger.warning("Loop exhaustion on %s for run %s: %s", edge_name, run_uuid, exhaust_reason)
        state["status"] = RunStatus.PARTIAL.value
        state["next_node"] = END
        err_msg = f"Loop exhausted on {edge_name}: {exhaust_reason}"
        state["errors"] = [*state.get("errors", []), err_msg]

        # Log escalation decision
        memory.log_decision(
            Decision(
                run_id=run_uuid,
                agent=AgentName.ORCHESTRATOR,
                category=DecisionCategory.ESCALATION,
                summary=f"Loop exhausted on {edge_name}",
                rationale=str(exhaust_reason),
            ),
        )

        # Log escalation message
        msg = Message.create(
            run_id=run_uuid,
            sender=AgentName.ORCHESTRATOR,
            recipient=to_agent,
            type=MessageType.ESCALATION,
            reason=exhaust_reason,
            severity=MessageSeverity.BLOCKING,
        )
        memory.log_message(msg)

        if events:
            events.emit(
                OrchestratorEvent(
                    event_type=EventType.LOOP_EXHAUSTED,
                    run_id=run_uuid,
                    agent=from_agent,
                    message=f"Loop {edge_name} exhausted: {exhaust_reason}",
                    data={"edge": edge_name, "reason": exhaust_reason},
                ),
            )

        return END

    # Allowed: record loop iteration
    iteration = budget.record_loop(edge_name)
    iterations = dict(state.get("iterations", {}))
    iterations[edge_name] = iteration
    state["iterations"] = iterations
    state["total_loops"] = budget.total_loops

    # Save pending feedback in state for the target agent
    state["pending_feedback"] = payload.model_dump(mode="json")
    state["affected_files"] = list(payload.affected_files)
    state["next_node"] = to_agent.value

    # Log FEEDBACK message
    msg = Message.create(
        run_id=run_uuid,
        sender=AgentName.ORCHESTRATOR,
        recipient=to_agent,
        type=MessageType.FEEDBACK,
        iteration=iteration,
        payload=payload,
        reason=reason,
        severity=MessageSeverity.WARNING,
    )
    memory.log_message(msg)

    # Log LOOP_TRIGGER decision
    memory.log_decision(
        Decision(
            run_id=run_uuid,
            agent=from_agent,
            category=DecisionCategory.LOOP_TRIGGER,
            summary=f"Feedback sent to {to_agent.value} ({edge_name} #{iteration}): {reason}",
            rationale=payload.evidence[:500],
        ),
    )

    if events:
        events.emit(
            OrchestratorEvent(
                event_type=EventType.FEEDBACK_SENT,
                run_id=run_uuid,
                agent=from_agent,
                message=f"Feedback from {from_agent.value} to {to_agent.value}: {reason}",
                data={
                    "edge": edge_name,
                    "iteration": iteration,
                    "feedback": payload.model_dump(mode="json"),
                },
            ),
        )

    logger.info(
        "Routed backward via %s (iteration %d) to %s",
        edge_name,
        iteration,
        to_agent.value,
    )
    return to_agent.value


# ---------------------------------------------------------------------------
# Evaluators: called inside node_func to update state and determine next step
# ---------------------------------------------------------------------------


def evaluate_analyst(state: GraphState) -> str:
    """Evaluate Analyst result and determine next node."""
    if state.get("status") in {RunStatus.PARTIAL.value, RunStatus.FAILED.value}:
        state["next_node"] = END
        return END
    state["next_node"] = AgentName.ARCHITECT.value
    return AgentName.ARCHITECT.value


def evaluate_architect(
    state: GraphState,
    memory: MemoryStore,
    budget: BudgetTracker,
    events: EventEmitter | None = None,
) -> str:
    """Evaluate Architect result: check for ambiguous requirements or proceed to Developer."""
    if state.get("status") in {RunStatus.PARTIAL.value, RunStatus.FAILED.value}:
        state["next_node"] = END
        return END

    run_uuid = UUID(state["run_id"])
    spec = memory.latest(run_uuid, Specification)

    ambiguity_flag = state.get("extra", {}).get("architect_ambiguity")
    has_open_questions = bool(spec and spec.open_questions)

    if has_open_questions or ambiguity_flag:
        questions = spec.open_questions if (spec and spec.open_questions) else [str(ambiguity_flag)]
        evidence = "\n".join(f"- {q}" for q in questions)
        payload = FeedbackPayload(
            what_failed="Requirements ambiguous or contradictory",
            evidence=f"Open questions remain:\n{evidence}",
            expected_change="Resolve open questions and clarify assumptions in the specification",
            requirement_ids=spec.requirement_ids() if spec else [],
        )
        return _handle_backward_edge(
            edge_name=EDGE_ARCHITECT_ANALYST,
            from_agent=AgentName.ARCHITECT,
            to_agent=AgentName.ANALYST,
            reason="Requirements ambiguous or contain unresolved open questions",
            payload=payload,
            state=state,
            memory=memory,
            budget=budget,
            events=events,
        )

    state["pending_feedback"] = None
    state["affected_files"] = []
    state["next_node"] = AgentName.DEVELOPER.value
    return AgentName.DEVELOPER.value


def evaluate_developer(
    state: GraphState,
    memory: MemoryStore,
    budget: BudgetTracker,
    events: EventEmitter | None = None,
) -> str:
    """Evaluate Developer result: check for design gaps or proceed to Tester."""
    if state.get("status") in {RunStatus.PARTIAL.value, RunStatus.FAILED.value}:
        state["next_node"] = END
        return END

    developer_error = state.get("extra", {}).get("developer_error")
    if developer_error:
        payload = FeedbackPayload(
            what_failed="Design infeasible or incomplete",
            evidence=str(developer_error),
            expected_change="Adjust dependencies, file manifest, or design structure",
        )
        return _handle_backward_edge(
            edge_name=EDGE_DEVELOPER_ARCHITECT,
            from_agent=AgentName.DEVELOPER,
            to_agent=AgentName.ARCHITECT,
            reason="Developer reported design infeasibility or static check gap",
            payload=payload,
            state=state,
            memory=memory,
            budget=budget,
            events=events,
        )

    state["pending_feedback"] = None
    state["affected_files"] = []
    state["next_node"] = AgentName.TESTER.value
    return AgentName.TESTER.value


def evaluate_tester(
    state: GraphState,
    memory: MemoryStore,
    budget: BudgetTracker,
    events: EventEmitter | None = None,
) -> str:
    """Evaluate Tester result: green -> Security, failing -> Developer or Analyst."""
    if state.get("status") in {RunStatus.PARTIAL.value, RunStatus.FAILED.value}:
        state["next_node"] = END
        return END

    run_uuid = UUID(state["run_id"])
    report = memory.latest(run_uuid, TestReport)

    if report is None or report.is_green:
        state["pending_feedback"] = None
        state["affected_files"] = []
        state["next_node"] = AgentName.SECURITY.value
        return AgentName.SECURITY.value

    # Failures exist
    failures = report.failures()
    spec_gap_failures = [f for f in failures if f.classification == FailureClassification.SPEC_GAP]

    if spec_gap_failures:
        evidence = "\n".join(
            f"- {f.name}: {f.trace or 'Unspecified behavior'}" for f in spec_gap_failures
        )
        payload = FeedbackPayload(
            what_failed="Specification gap revealed by test failure",
            evidence=evidence,
            expected_change=(
                "Add requirement and acceptance criteria covering the unspecified behavior"
            ),
            requirement_ids=[rid for f in spec_gap_failures for rid in f.requirement_ids],
        )
        return _handle_backward_edge(
            edge_name=EDGE_TESTER_ANALYST,
            from_agent=AgentName.TESTER,
            to_agent=AgentName.ANALYST,
            reason="Test failure revealed a missing or incomplete specification requirement",
            payload=payload,
            state=state,
            memory=memory,
            budget=budget,
            events=events,
        )

    # Code-level failure
    evidence_parts: list[str] = []
    if report.failed > 0:
        fail_list = "\n".join(f"- {f.name}: {f.trace}" for f in failures[:5])
        evidence_parts.append(f"{report.failed} tests failed:\n{fail_list}")
    if report.coverage_percent < report.coverage_threshold:
        evidence_parts.append(
            f"Coverage {report.coverage_percent:.1f}% below "
            f"threshold {report.coverage_threshold:.1f}%"
        )
    evidence = "\n\n".join(evidence_parts)

    affected = list(state.get("extra", {}).get("test_affected_files", []))
    if not affected:
        design = memory.latest(run_uuid, Design)
        if design:
            affected = [
                f.path
                for f in design.file_manifest
                if f.path.endswith(".py") and not f.path.startswith("tests/")
            ]

    payload = FeedbackPayload(
        what_failed="Tests failed or coverage below threshold",
        evidence=evidence,
        expected_change="Fix code implementation to pass all tests and meet coverage threshold",
        affected_files=affected,
        requirement_ids=[rid for f in failures for rid in f.requirement_ids],
    )
    fail_summary = (
        f"Test health failed: {report.failed} failures, "
        f"{report.coverage_percent:.1f}% coverage"
    )
    return _handle_backward_edge(
        edge_name=EDGE_TESTER_DEVELOPER,
        from_agent=AgentName.TESTER,
        to_agent=AgentName.DEVELOPER,
        reason=fail_summary,
        payload=payload,
        state=state,
        memory=memory,
        budget=budget,
        events=events,
    )


def evaluate_security(
    state: GraphState,
    memory: MemoryStore,
    budget: BudgetTracker,
    events: EventEmitter | None = None,
) -> str:
    """Evaluate Security result: pass -> DevOps, findings -> Developer or Architect."""
    if state.get("status") in {RunStatus.PARTIAL.value, RunStatus.FAILED.value}:
        state["next_node"] = END
        return END

    run_uuid = UUID(state["run_id"])
    report = memory.latest(run_uuid, SecurityReport)

    if report is None:
        state["pending_feedback"] = None
        state["affected_files"] = []
        state["next_node"] = AgentName.DEVOPS.value
        return AgentName.DEVOPS.value

    blocking = report.blocking_findings()
    blocking_deps = [v for v in report.dependency_vulnerabilities if v.severity.is_blocking]
    has_blocking = bool(blocking or blocking_deps or report.secrets_found > 0)

    if report.verdict == "pass" and not has_blocking:
        state["pending_feedback"] = None
        state["affected_files"] = []
        state["next_node"] = AgentName.DEVOPS.value
        return AgentName.DEVOPS.value

    # Design scope
    design_flaws = [f for f in blocking if f.scope == FindingScope.DESIGN]
    if design_flaws:
        evidence = "\n".join(
            f"- {f.title} ({f.cwe or 'No CWE'}): {f.description} (Remediation: {f.remediation})"
            for f in design_flaws
        )
        payload = FeedbackPayload(
            what_failed="Security scan identified design-level flaws",
            evidence=evidence,
            expected_change="Add security controls and architectural safeguards into the design",
        )
        return _handle_backward_edge(
            edge_name=EDGE_SECURITY_ARCHITECT,
            from_agent=AgentName.SECURITY,
            to_agent=AgentName.ARCHITECT,
            reason="Design-level security flaw detected (e.g. missing authN/authZ or CWE-284)",
            payload=payload,
            state=state,
            memory=memory,
            budget=budget,
            events=events,
        )

    # Code scope
    evidence_parts: list[str] = []
    affected_files: list[str] = []
    for f in blocking:
        loc = f"{f.file}:{f.line}" if (f.file and f.line) else (f.file or "code")
        f_cwe = f.cwe or "No CWE"
        evidence_parts.append(
            f"- [{f.severity.value.upper()}] {f.title} ({f_cwe}) at {loc}: {f.description}"
        )
        if f.file and f.file not in affected_files and not f.file.startswith("tests/"):
            affected_files.append(f.file)

    evidence_parts.extend(
        f"- Vulnerable dependency {dep.package}=={dep.installed_version} ({dep.vuln_id})"
        for dep in blocking_deps
    )

    if report.secrets_found > 0:
        evidence_parts.append(f"- {report.secrets_found} hard-coded secrets detected")

    payload = FeedbackPayload(
        what_failed="Security scan failed with blocking code issues",
        evidence="\n".join(evidence_parts),
        expected_change="Fix security vulnerabilities and remove hardcoded secrets",
        affected_files=affected_files,
    )
    return _handle_backward_edge(
        edge_name=EDGE_SECURITY_DEVELOPER,
        from_agent=AgentName.SECURITY,
        to_agent=AgentName.DEVELOPER,
        reason="HIGH/CRITICAL finding or target CWE found in generated code",
        payload=payload,
        state=state,
        memory=memory,
        budget=budget,
        events=events,
    )


def evaluate_devops(
    state: GraphState,
    memory: MemoryStore,
    budget: BudgetTracker,
    events: EventEmitter | None = None,
) -> str:
    """Evaluate DevOps result: build/smoke pass -> END, failure -> Developer."""
    if state.get("status") in {RunStatus.PARTIAL.value, RunStatus.FAILED.value}:
        state["next_node"] = END
        return END

    run_uuid = UUID(state["run_id"])
    package = memory.latest(run_uuid, DeploymentPackage)

    devops_error = state.get("extra", {}).get("devops_error")
    failed = bool(
        devops_error or (package and (not package.build_succeeded or not package.smoke_test_passed))
    )

    if failed:
        if devops_error:
            log = str(devops_error)
        elif package:
            log = package.build_log_excerpt
        else:
            log = "Docker build failed"

        affected = list(state.get("extra", {}).get("devops_affected_files", []))
        if not affected:
            affected = ["app/main.py"]

        payload = FeedbackPayload(
            what_failed="Docker build or /health smoke test failed",
            evidence=log[-2000:],
            expected_change=(
                "Fix application entrypoint, imports, or dependencies "
                "so container starts and /health answers 200"
            ),
            affected_files=affected,
        )
        return _handle_backward_edge(
            edge_name=EDGE_DEVOPS_DEVELOPER,
            from_agent=AgentName.DEVOPS,
            to_agent=AgentName.DEVELOPER,
            reason="Docker build or container smoke test failed",
            payload=payload,
            state=state,
            memory=memory,
            budget=budget,
            events=events,
        )

    # Successfully completed
    state["status"] = RunStatus.COMPLETED.value
    state["pending_feedback"] = None
    state["affected_files"] = []
    state["next_node"] = END
    if events:
        events.emit(
            OrchestratorEvent(
                event_type=EventType.RUN_COMPLETED,
                run_id=run_uuid,
                agent=AgentName.ORCHESTRATOR,
                message="Orchestrator pipeline completed successfully",
                data={"status": state["status"]},
            ),
        )
    return END


# ---------------------------------------------------------------------------
# Router functions: called by LangGraph conditional edges
# (Supports both runtime LangGraph single-arg call and direct multi-arg testing)
# ---------------------------------------------------------------------------


def route_analyst(state: GraphState, *args: Any, **kwargs: Any) -> str:
    if state.get("status") in {RunStatus.PARTIAL.value, RunStatus.FAILED.value}:
        return END
    if args or kwargs:
        return evaluate_analyst(state)
    return state.get("next_node") or AgentName.ARCHITECT.value


def route_architect(state: GraphState, *args: Any, **kwargs: Any) -> str:
    if state.get("status") in {RunStatus.PARTIAL.value, RunStatus.FAILED.value}:
        return END
    if args or kwargs:
        return evaluate_architect(state, *args, **kwargs)
    return state.get("next_node") or AgentName.DEVELOPER.value


def route_developer(state: GraphState, *args: Any, **kwargs: Any) -> str:
    if state.get("status") in {RunStatus.PARTIAL.value, RunStatus.FAILED.value}:
        return END
    if args or kwargs:
        return evaluate_developer(state, *args, **kwargs)
    return state.get("next_node") or AgentName.TESTER.value


def route_tester(state: GraphState, *args: Any, **kwargs: Any) -> str:
    if state.get("status") in {RunStatus.PARTIAL.value, RunStatus.FAILED.value}:
        return END
    if args or kwargs:
        return evaluate_tester(state, *args, **kwargs)
    return state.get("next_node") or AgentName.SECURITY.value


def route_security(state: GraphState, *args: Any, **kwargs: Any) -> str:
    if state.get("status") in {RunStatus.PARTIAL.value, RunStatus.FAILED.value}:
        return END
    if args or kwargs:
        return evaluate_security(state, *args, **kwargs)
    return state.get("next_node") or AgentName.DEVOPS.value


def route_devops(state: GraphState, *args: Any, **kwargs: Any) -> str:
    if state.get("status") in {RunStatus.PARTIAL.value, RunStatus.FAILED.value}:
        return END
    if args or kwargs:
        return evaluate_devops(state, *args, **kwargs)
    return state.get("next_node") or END
