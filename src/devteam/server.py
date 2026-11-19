"""FastAPI REST API server for devteam multi-agent system (§1, §9 Phase 8).

Exposes endpoints to submit runs, inspect progress, retrieve artifacts,
and approve human-review stages.
"""

from __future__ import annotations

import contextlib
import logging
import threading
from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import BackgroundTasks, FastAPI, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field

from devteam import __version__
from devteam.config import LLMConfig, LLMProvider, Settings, load_settings
from devteam.memory.store import MemoryStore, RunNotFoundError, RunStatus
from devteam.orchestrator import EventEmitter, OrchestratorEvent
from devteam.pipeline import create_orchestrator, run_pipeline

logger = logging.getLogger(__name__)

app = FastAPI(
    title="devteam API",
    version=__version__,
    description="REST API for the devteam multi-agent software development system.",
)

# In-memory tracking for active orchestrators and live event streams
_ACTIVE_ORCHESTRATORS: dict[str, Any] = {}
_RUN_EVENTS: dict[str, list[dict[str, Any]]] = {}
_LOCK = threading.Lock()


def get_memory_store(settings: Settings | None = None) -> MemoryStore:
    cfg = settings or load_settings()
    return MemoryStore(cfg.workspaces_dir / "devteam.db")


# ---------------------------------------------------------------------------
# Request & Response Schemas
# ---------------------------------------------------------------------------


class RunCreateRequest(BaseModel):
    """Payload to initiate a new multi-agent run."""

    model_config = ConfigDict(extra="ignore")

    request: str | None = Field(
        default=None,
        description="Natural language request (e.g. 'Create a student management API').",
    )
    baxbench_id: str | None = Field(
        default=None,
        description="BaxBench scenario task_id or scenario_id (e.g. 'ClickCount-Python-FastAPI').",
    )
    human_review: bool = Field(
        default=False,
        description="Pause after Analyst and Architect for human approval.",
    )
    provider: str | None = Field(
        default=None,
        description="LLM provider override (e.g. 'openai', 'anthropic', 'fake').",
    )
    model: str | None = Field(
        default=None,
        description="LLM model name override.",
    )


class RunCreateResponse(BaseModel):
    run_id: str
    status: str
    message: str


class RunSummary(BaseModel):
    run_id: str
    request: str
    status: str
    created_at: datetime
    updated_at: datetime


class RunDetailResponse(BaseModel):
    run_id: str
    request: str
    status: str
    created_at: datetime
    updated_at: datetime
    artifacts: dict[str, str]
    decisions_count: int
    history_count: int


# ---------------------------------------------------------------------------
# Worker execution
# ---------------------------------------------------------------------------


def _execute_run(
    run_id: UUID,
    payload: RunCreateRequest,
    settings: Settings,
    memory: MemoryStore,
) -> None:
    events = EventEmitter()
    run_id_str = str(run_id)

    with _LOCK:
        _RUN_EVENTS[run_id_str] = []

    def on_event(evt: OrchestratorEvent) -> None:
        with _LOCK:
            _RUN_EVENTS.setdefault(run_id_str, []).append(evt.model_dump(mode="json"))

    events.subscribe(on_event)

    # Optional provider/model override
    if payload.provider or payload.model:
        provider = LLMProvider(payload.provider) if payload.provider else settings.llm.provider
        model_name = payload.model or settings.llm.model
        new_llm = LLMConfig(
            provider=provider,
            model=model_name,
            api_key=settings.llm.api_key,
            temperature=settings.llm.temperature,
            max_retries=settings.llm.max_retries,
            request_timeout=settings.llm.request_timeout,
        )
        settings = Settings(
            llm=new_llm,
            judge=settings.judge,
            budget=settings.budget,
            logging=settings.logging,
            project_root=settings.project_root,
            workspaces_dir=settings.workspaces_dir,
            data_dir=settings.data_dir,
        )

    orch = create_orchestrator(
        settings=settings,
        memory=memory,
        events=events,
        human_review=payload.human_review,
    )

    with _LOCK:
        _ACTIVE_ORCHESTRATORS[run_id_str] = orch

    try:
        run_pipeline(
            request=payload.request,
            baxbench_id=payload.baxbench_id,
            settings=settings,
            memory=memory,
            orchestrator=orch,
            events=events,
            run_id=run_id,
            human_review=payload.human_review,
        )
    except Exception as exc:
        logger.exception("Run %s failed", run_id)
        with _LOCK:
            _RUN_EVENTS.setdefault(run_id_str, []).append({
                "event_type": "run_failed",
                "run_id": run_id_str,
                "message": f"Execution error: {exc}",
            })
        with contextlib.suppress(Exception):
            memory.set_run_status(run_id, RunStatus.FAILED)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@app.get("/health", summary="Health check")
def health() -> dict[str, str]:
    return {"status": "ok", "version": __version__}


@app.post("/runs", response_model=RunCreateResponse, status_code=status.HTTP_201_CREATED)
def submit_run(
    payload: RunCreateRequest,
    background_tasks: BackgroundTasks,
) -> RunCreateResponse:
    """Submit a new multi-agent pipeline run."""
    if not payload.request and not payload.baxbench_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Either 'request' or 'baxbench_id' must be specified.",
        )

    settings = load_settings()
    memory = get_memory_store(settings)
    display_request = payload.request or f"BaxBench: {payload.baxbench_id}"
    run_id = memory.create_run(display_request)

    background_tasks.add_task(_execute_run, run_id, payload, settings, memory)

    return RunCreateResponse(
        run_id=str(run_id),
        status=RunStatus.RUNNING.value,
        message=f"Pipeline execution initiated for run {run_id}",
    )


@app.get("/runs", response_model=list[RunSummary])
def list_runs() -> list[RunSummary]:
    """List all pipeline runs."""
    memory = get_memory_store()
    runs = memory.list_runs()
    return [
        RunSummary(
            run_id=str(r.run_id),
            request=r.request,
            status=r.status.value,
            created_at=r.created_at,
            updated_at=r.updated_at,
        )
        for r in runs
    ]


@app.get("/runs/{run_id}", response_model=RunDetailResponse)
def get_run(run_id: str) -> RunDetailResponse:
    """Get detailed status and artifact summary of a run."""
    try:
        run_uuid = UUID(run_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid UUID: {run_id}",
        ) from exc

    memory = get_memory_store()
    try:
        run_info = memory.get_run(run_uuid)
    except RunNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Run {run_id} not found",
        ) from exc

    stored_artifacts = memory.list_artifacts(run_uuid)
    artifacts_map = {str(a.ref.kind.value): str(a.ref) for a in stored_artifacts}
    decisions = memory.get_decisions(run_uuid)
    history = memory.history(run_uuid)

    return RunDetailResponse(
        run_id=str(run_info.run_id),
        request=run_info.request,
        status=run_info.status.value,
        created_at=run_info.created_at,
        updated_at=run_info.updated_at,
        artifacts=artifacts_map,
        decisions_count=len(decisions),
        history_count=len(history),
    )


@app.get("/runs/{run_id}/artifacts")
def list_run_artifacts(run_id: str) -> list[dict[str, Any]]:
    """List all versioned artifacts recorded for a run."""
    try:
        run_uuid = UUID(run_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid UUID: {run_id}",
        ) from exc

    memory = get_memory_store()
    try:
        memory.get_run(run_uuid)
    except RunNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Run {run_id} not found",
        ) from exc

    artifacts = memory.list_artifacts(run_uuid)
    return [
        {
            "ref": str(a.ref),
            "kind": a.ref.kind.value,
            "version": a.ref.version,
            "created_by": a.created_by.value,
            "created_at": a.created_at.isoformat(),
        }
        for a in artifacts
    ]


@app.get("/runs/{run_id}/artifacts/{kind}")
def get_run_artifact(run_id: str, kind: str) -> dict[str, Any]:
    """Retrieve the payload of the latest version of an artifact kind."""
    try:
        run_uuid = UUID(run_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid UUID: {run_id}",
        ) from exc

    memory = get_memory_store()
    try:
        memory.get_run(run_uuid)
    except RunNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Run {run_id} not found",
        ) from exc

    # Search for latest artifact matching kind
    matching = [a for a in memory.list_artifacts(run_uuid) if a.ref.kind.value == kind]
    if not matching:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No artifact of kind '{kind}' found for run {run_id}",
        )

    latest_item = max(matching, key=lambda a: a.ref.version)
    stored = memory.get_artifact(run_uuid, latest_item.ref)
    return {
        "ref": str(stored.ref),
        "created_by": stored.created_by.value,
        "created_at": stored.created_at.isoformat(),
        "content": stored.artifact.model_dump(mode="json"),
    }


@app.get("/runs/{run_id}/events")
def get_run_events(run_id: str) -> list[dict[str, Any]]:
    """Get the live/recorded event stream timeline for a run."""
    with _LOCK:
        if run_id in _RUN_EVENTS:
            return list(_RUN_EVENTS[run_id])

    # Fall back to SQLite memory history if not in memory cache
    try:
        run_uuid = UUID(run_id)
        memory = get_memory_store()
        history = memory.history(run_uuid)
        return [
            {
                "timestamp": h.timestamp.isoformat(),
                "event_type": h.event,
                "message": h.summary,
                "data": h.data,
            }
            for h in history
        ]
    except Exception:
        return []


@app.post("/runs/{run_id}/approve")
def approve_human_review(run_id: str) -> dict[str, Any]:
    """Resume execution of an interrupted run paused for human review."""
    with _LOCK:
        orch = _ACTIVE_ORCHESTRATORS.get(run_id)

    if not orch:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No active orchestrator session found for run {run_id}",
        )

    try:
        config = {"configurable": {"thread_id": run_id}}
        resumed_state = orch.graph.invoke(None, config=config)
        return {
            "run_id": run_id,
            "status": resumed_state.get("status", "running"),
            "next_node": str(resumed_state.get("next_node")),
        }
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error resuming run: {exc}",
        ) from exc
