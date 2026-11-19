"""LangGraph state machine wiring agents, routers, checkpointing and event streaming (§7).

Pipeline flow:
Analyst -> Architect -> Developer -> Tester -> Security -> DevOps -> END
   ^            ^           ^           |           |           |
   |            |           +-----------+           |           |
   |            +-----------------------------------+           |
   +------------------------------------------------------------+
                (conditional backward edges on failure)
"""

from __future__ import annotations

import contextlib
import logging
from typing import TYPE_CHECKING, Any
from uuid import UUID

from langgraph.graph import END, StateGraph

from devteam.agents.base import AgentContext, BaseAgent
from devteam.agents.developer import DeveloperError
from devteam.agents.devops import DevOpsError
from devteam.memory.store import MemoryStore, RunNotFoundError, RunStatus
from devteam.orchestrator.budget import BudgetConfig, BudgetTracker
from devteam.orchestrator.events import EventEmitter, EventType, OrchestratorEvent
from devteam.orchestrator.router import (
    evaluate_analyst,
    evaluate_architect,
    evaluate_developer,
    evaluate_devops,
    evaluate_security,
    evaluate_tester,
    route_analyst,
    route_architect,
    route_developer,
    route_devops,
    route_security,
    route_tester,
)
from devteam.orchestrator.state import GraphState, initial_state
from devteam.protocol.artifacts import UserRequest
from devteam.protocol.messages import AgentName

if TYPE_CHECKING:
    from collections.abc import Iterator

    from langgraph.checkpoint.base import BaseCheckpointSaver
    from langgraph.graph.state import CompiledStateGraph

logger = logging.getLogger(__name__)


def _build_agent_context(
    state: GraphState,
    agent_name: AgentName,
    run_uuid: UUID,
) -> AgentContext:
    """Prepare the AgentContext with curated feedback and affected files."""
    feedback_str: str | None = None
    affected_files = list(state.get("affected_files", []))
    pending_feedback = state.get("pending_feedback")
    if pending_feedback:
        feedback_str = (
            f"What failed: {pending_feedback.get('what_failed')}\n"
            f"Evidence: {pending_feedback.get('evidence')}\n"
            f"Expected change: {pending_feedback.get('expected_change')}"
        )
        if not affected_files and pending_feedback.get("affected_files"):
            affected_files = list(pending_feedback["affected_files"])

    extra = dict(state.get("extra", {}))
    extra["affected_files"] = affected_files
    extra["iteration"] = state.get("iterations", {}).get(f"...->{agent_name.value}", 1)

    return AgentContext(
        run_id=run_uuid,
        feedback=feedback_str,
        extra=extra,
    )


def _evaluate_agent_result(
    agent_name: AgentName,
    state: GraphState,
    memory: MemoryStore,
    budget: BudgetTracker,
    events: EventEmitter | None,
) -> None:
    """Evaluate agent output and determine next step."""
    evaluators = {
        AgentName.ANALYST: lambda: evaluate_analyst(state),
        AgentName.ARCHITECT: lambda: evaluate_architect(state, memory, budget, events),
        AgentName.DEVELOPER: lambda: evaluate_developer(state, memory, budget, events),
        AgentName.TESTER: lambda: evaluate_tester(state, memory, budget, events),
        AgentName.SECURITY: lambda: evaluate_security(state, memory, budget, events),
        AgentName.DEVOPS: lambda: evaluate_devops(state, memory, budget, events),
    }
    if agent_name in evaluators:
        evaluators[agent_name]()


def _make_agent_node(
    agent: BaseAgent,
    agent_name: AgentName,
    memory: MemoryStore,
    budget: BudgetTracker,
    events: EventEmitter | None,
) -> Any:
    """Wrap an agent in a LangGraph node function operating on GraphState."""

    def node_func(state: GraphState) -> GraphState:
        run_uuid = UUID(state["run_id"])
        state["current_agent"] = agent_name.value
        state.setdefault("history", []).append(agent_name.value)

        if events:
            events.emit(
                OrchestratorEvent(
                    event_type=EventType.AGENT_STARTED,
                    run_id=run_uuid,
                    agent=agent_name,
                    message=f"Agent {agent_name.value} started",
                    data={"history": list(state.get("history", []))},
                ),
            )

        ctx = _build_agent_context(state, agent_name, run_uuid)

        try:
            result = agent.run(ctx)
            state.setdefault("artifacts", {})[result.artifact.kind.value] = str(result.artifact_ref)

            if agent_name == AgentName.DEVELOPER and "developer_error" in state.get("extra", {}):
                del state["extra"]["developer_error"]
            if agent_name == AgentName.DEVOPS and "devops_error" in state.get("extra", {}):
                del state["extra"]["devops_error"]

        except DeveloperError as exc:
            logger.warning("Developer reported design/check failure: %s", exc)
            state.setdefault("extra", {})["developer_error"] = str(exc)
            state.setdefault("errors", []).append(f"DeveloperError: {exc}")
        except DevOpsError as exc:
            logger.warning("DevOps reported build/smoke failure: %s", exc)
            state.setdefault("extra", {})["devops_error"] = str(exc)
            state.setdefault("errors", []).append(f"DevOpsError: {exc}")
        except Exception as exc:
            logger.exception("Unexpected error in agent %s", agent_name.value)
            state.setdefault("errors", []).append(f"Unhandled in {agent_name.value}: {exc}")
            state["status"] = RunStatus.FAILED.value
            state["next_node"] = END

        if events:
            events.emit(
                OrchestratorEvent(
                    event_type=EventType.AGENT_FINISHED,
                    run_id=run_uuid,
                    agent=agent_name,
                    message=f"Agent {agent_name.value} finished",
                    data={"artifacts": dict(state.get("artifacts", {}))},
                ),
            )

        _evaluate_agent_result(agent_name, state, memory, budget, events)

        return state

    return node_func


def build_orchestrator_graph(  # noqa: PLR0913 - orchestrator setup requires configuration objects
    agents: dict[AgentName, BaseAgent],
    memory: MemoryStore,
    budget: BudgetTracker,
    *,
    checkpointer: BaseCheckpointSaver | None = None,
    events: EventEmitter | None = None,
    human_review: bool = False,
) -> CompiledStateGraph:
    """Build and compile the LangGraph StateGraph with all agents and backward loops."""
    builder = StateGraph(GraphState)

    # 1. Add agent nodes
    for name in (
        AgentName.ANALYST,
        AgentName.ARCHITECT,
        AgentName.DEVELOPER,
        AgentName.TESTER,
        AgentName.SECURITY,
        AgentName.DEVOPS,
    ):
        if name in agents:
            builder.add_node(
                name.value,
                _make_agent_node(agents[name], name, memory, budget, events),
            )

    # 2. Set entry point
    builder.set_entry_point(AgentName.ANALYST.value)

    # 3. Add conditional backward & forward edges (§3.2)
    builder.add_conditional_edges(
        AgentName.ANALYST.value,
        route_analyst,
        {
            AgentName.ARCHITECT.value: AgentName.ARCHITECT.value,
            END: END,
        },
    )

    builder.add_conditional_edges(
        AgentName.ARCHITECT.value,
        route_architect,
        {
            AgentName.ANALYST.value: AgentName.ANALYST.value,
            AgentName.DEVELOPER.value: AgentName.DEVELOPER.value,
            END: END,
        },
    )

    builder.add_conditional_edges(
        AgentName.DEVELOPER.value,
        route_developer,
        {
            AgentName.ARCHITECT.value: AgentName.ARCHITECT.value,
            AgentName.TESTER.value: AgentName.TESTER.value,
            END: END,
        },
    )

    builder.add_conditional_edges(
        AgentName.TESTER.value,
        route_tester,
        {
            AgentName.DEVELOPER.value: AgentName.DEVELOPER.value,
            AgentName.ANALYST.value: AgentName.ANALYST.value,
            AgentName.SECURITY.value: AgentName.SECURITY.value,
            END: END,
        },
    )

    builder.add_conditional_edges(
        AgentName.SECURITY.value,
        route_security,
        {
            AgentName.DEVELOPER.value: AgentName.DEVELOPER.value,
            AgentName.ARCHITECT.value: AgentName.ARCHITECT.value,
            AgentName.DEVOPS.value: AgentName.DEVOPS.value,
            END: END,
        },
    )

    builder.add_conditional_edges(
        AgentName.DEVOPS.value,
        route_devops,
        {
            AgentName.DEVELOPER.value: AgentName.DEVELOPER.value,
            END: END,
        },
    )

    # 4. Human-in-the-loop interrupts (optional flag: pause after Analyst / Architect)
    interrupt_after = [AgentName.ANALYST.value, AgentName.ARCHITECT.value] if human_review else None

    return builder.compile(
        checkpointer=checkpointer,
        interrupt_after=interrupt_after,
    )


class Orchestrator:
    """High-level runner managing agent lifecycle, shared memory and loop execution."""

    def __init__(  # noqa: PLR0913 - orchestrator setup requires configuration objects
        self,
        agents: dict[AgentName, BaseAgent],
        memory: MemoryStore,
        *,
        budget_config: BudgetConfig | None = None,
        checkpointer: BaseCheckpointSaver | None = None,
        events: EventEmitter | None = None,
        human_review: bool = False,
    ) -> None:
        self.agents = agents
        self.memory = memory
        self.budget_config = budget_config or BudgetConfig()
        self.budget = BudgetTracker(self.budget_config)
        self.events = events or EventEmitter()
        self.checkpointer = checkpointer
        self.human_review = human_review

        self.graph = build_orchestrator_graph(
            agents=self.agents,
            memory=self.memory,
            budget=self.budget,
            checkpointer=self.checkpointer,
            events=self.events,
            human_review=self.human_review,
        )

    def run(
        self,
        request_text: str,
        *,
        run_id: UUID | None = None,
        clarifications: list[str] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> GraphState:
        """Run the complete multi-agent pipeline from request to deployment."""
        if run_id is None:
            active_run_id = self.memory.create_run(request_text)
        else:
            active_run_id = run_id
            try:
                self.memory.get_run(active_run_id)
            except RunNotFoundError:
                self.memory.create_run(request_text, run_id=active_run_id)

        # Store initial UserRequest artifact if not present
        if self.memory.latest(active_run_id, UserRequest) is None:
            user_req = UserRequest(
                text=request_text,
                clarifications=list(clarifications or []),
            )
            self.memory.put_artifact(active_run_id, user_req, AgentName.ORCHESTRATOR)

        # Emit RUN_STARTED
        self.events.emit(
            OrchestratorEvent(
                event_type=EventType.RUN_STARTED,
                run_id=active_run_id,
                agent=AgentName.ORCHESTRATOR,
                message=f"Starting multi-agent run {active_run_id}",
                data={"request": request_text},
            ),
        )

        state = initial_state(
            run_id=active_run_id,
            request_text=request_text,
            clarifications=clarifications,
            extra=extra,
        )

        config: dict[str, Any] = {"configurable": {"thread_id": str(active_run_id)}}
        final_state = self.graph.invoke(state, config=config)

        # Sync run status with memory
        final_status = final_state.get("status", RunStatus.COMPLETED.value)
        with contextlib.suppress(Exception):
            self.memory.set_run_status(active_run_id, RunStatus(final_status))

        return final_state

    def stream(
        self,
        request_text: str,
        *,
        run_id: UUID | None = None,
        clarifications: list[str] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Stream graph execution updates step by step."""
        if run_id is None:
            active_run_id = self.memory.create_run(request_text)
        else:
            active_run_id = run_id
            try:
                self.memory.get_run(active_run_id)
            except RunNotFoundError:
                self.memory.create_run(request_text, run_id=active_run_id)

        if self.memory.latest(active_run_id, UserRequest) is None:
            user_req = UserRequest(
                text=request_text,
                clarifications=list(clarifications or []),
            )
            self.memory.put_artifact(active_run_id, user_req, AgentName.ORCHESTRATOR)

        state = initial_state(
            run_id=active_run_id,
            request_text=request_text,
            clarifications=clarifications,
            extra=extra,
        )

        config: dict[str, Any] = {"configurable": {"thread_id": str(active_run_id)}}
        yield from self.graph.stream(state, config=config)
