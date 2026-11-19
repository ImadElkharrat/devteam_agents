"""Pipeline wiring factory connecting agents, memory, budget, and orchestrator (§3, §7, §9 Phase 8).

Provides reusable orchestration construction for CLI, REST API, and Benchmark runner.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from devteam.agents import (
    AnalystAgent,
    ArchitectAgent,
    DeveloperAgent,
    DevOpsAgent,
    SecurityAgent,
    TesterAgent,
)
from devteam.config import Settings, load_settings
from devteam.datasets.baxbench import BaxBenchScenario, load_scenarios
from devteam.llm.client import LLMClient
from devteam.memory.store import MemoryStore
from devteam.orchestrator import BudgetConfig, EventEmitter, GraphState, Orchestrator
from devteam.protocol.messages import AgentName

if TYPE_CHECKING:
    from uuid import UUID

    from langgraph.checkpoint.base import BaseCheckpointSaver

logger = logging.getLogger(__name__)


def _load_available_scenarios(search_dirs: list[Path]) -> list[BaxBenchScenario]:
    seen_files: set[Path] = set()
    scenarios: list[BaxBenchScenario] = []
    for d in search_dirs:
        if not d.exists() or not d.is_dir():
            continue
        for csv_file in d.glob("*baxbench*.csv"):
            resolved = csv_file.resolve()
            if resolved not in seen_files:
                seen_files.add(resolved)
                try:
                    scenarios.extend(load_scenarios(resolved))
                except Exception as exc:
                    logger.debug("Failed reading %s: %s", csv_file, exc)
    return scenarios


def resolve_baxbench_scenario(
    baxbench_id: str,
    *,
    data_dir: Path | str | None = None,
) -> BaxBenchScenario:
    """Find a BaxBench scenario by task_id or scenario_id across data directories."""
    cleaned_id = baxbench_id.strip()
    search_dirs: list[Path] = []
    if data_dir:
        search_dirs.append(Path(data_dir))
    search_dirs.extend([
        Path("data"),
        Path("benchmarks"),
        Path.cwd() / "data",
        Path.cwd() / "benchmarks",
    ])

    all_scenarios = _load_available_scenarios(search_dirs)

    # 1. Exact match on task_id or scenario_id
    for scenario in all_scenarios:
        if cleaned_id in (scenario.task_id, scenario.scenario_id):
            return scenario

    # 2. Normalized prefix / case-insensitive match
    norm = cleaned_id.lower().removeprefix("baxbench-").removeprefix("autobaxbench-")
    for scenario in all_scenarios:
        if scenario.task_id.lower() == norm or scenario.scenario_id.lower() == norm:
            return scenario
        if scenario.scenario_id.lower().startswith(norm):
            return scenario

    available = sorted({s.task_id for s in all_scenarios})
    avail_summary = ", ".join(available[:10])
    raise ValueError(
        f"BaxBench scenario '{baxbench_id}' not found. Available scenarios: {avail_summary}...",
    )


def build_default_agents(
    memory: MemoryStore,
    workspaces_dir: Path,
    *,
    clients: dict[AgentName, LLMClient] | None = None,
    settings: Settings | None = None,
) -> dict[AgentName, Any]:
    """Create the standard set of 6 specialist agents with either real or provided LLM clients."""
    settings = settings or load_settings()
    active_clients = clients or {name: LLMClient(settings.llm) for name in AgentName}

    return {
        AgentName.ANALYST: AnalystAgent(active_clients[AgentName.ANALYST], memory),
        AgentName.ARCHITECT: ArchitectAgent(active_clients[AgentName.ARCHITECT], memory),
        AgentName.DEVELOPER: DeveloperAgent(
            active_clients[AgentName.DEVELOPER], memory, workspaces_dir
        ),
        AgentName.TESTER: TesterAgent(active_clients[AgentName.TESTER], memory, workspaces_dir),
        AgentName.SECURITY: SecurityAgent(
            active_clients[AgentName.SECURITY], memory, workspaces_dir
        ),
        AgentName.DEVOPS: DevOpsAgent(active_clients[AgentName.DEVOPS], memory, workspaces_dir),
    }


def create_orchestrator(  # noqa: PLR0913
    settings: Settings | None = None,
    memory: MemoryStore | None = None,
    *,
    events: EventEmitter | None = None,
    checkpointer: BaseCheckpointSaver | None = None,
    human_review: bool = False,
    clients: dict[AgentName, LLMClient] | None = None,
    custom_agents: dict[AgentName, Any] | None = None,
) -> Orchestrator:
    """Build a fully wired Orchestrator configured with agents, budget, and checkpointing."""
    settings = settings or load_settings()
    memory_store = memory or MemoryStore(settings.workspaces_dir / "devteam.db")

    agents = custom_agents or build_default_agents(
        memory_store,
        settings.workspaces_dir,
        clients=clients,
        settings=settings,
    )

    budget_config = BudgetConfig(
        max_edge_iterations=settings.budget.max_loops_per_edge,
        max_tokens=settings.budget.max_tokens_per_run,
        max_wall_time_seconds=float(settings.budget.max_wall_time_seconds),
    )

    return Orchestrator(
        agents=agents,
        memory=memory_store,
        budget_config=budget_config,
        checkpointer=checkpointer,
        events=events or EventEmitter(),
        human_review=human_review,
    )


def run_pipeline(  # noqa: PLR0913
    request: str | None = None,
    *,
    baxbench_id: str | None = None,
    settings: Settings | None = None,
    memory: MemoryStore | None = None,
    orchestrator: Orchestrator | None = None,
    events: EventEmitter | None = None,
    checkpointer: BaseCheckpointSaver | None = None,
    human_review: bool = False,
    clients: dict[AgentName, LLMClient] | None = None,
    run_id: UUID | None = None,
) -> tuple[Orchestrator, GraphState]:
    """Execute the multi-agent pipeline from natural-language request or BaxBench ID."""
    settings = settings or load_settings()
    active_orch = orchestrator or create_orchestrator(
        settings=settings,
        memory=memory,
        events=events,
        checkpointer=checkpointer,
        human_review=human_review,
        clients=clients,
    )

    extra: dict[str, Any] = {}
    actual_prompt: str

    if baxbench_id:
        scenario = resolve_baxbench_scenario(baxbench_id, data_dir=settings.data_dir)
        actual_prompt = scenario.prompt()
        if request and request.strip():
            actual_prompt = f"{actual_prompt}\n\nAdditional user instructions:\n{request.strip()}"
        extra["reference_openapi"] = scenario.api_specification
        extra["expected_cwes"] = scenario.potential_cwes
        extra["strict_contract"] = True
        extra["baxbench_task_id"] = scenario.task_id
    elif request and request.strip():
        actual_prompt = request.strip()
    else:
        raise ValueError("Either a natural language request or --baxbench-id must be provided.")

    final_state = active_orch.run(
        actual_prompt,
        run_id=run_id,
        extra=extra,
    )

    return active_orch, final_state
