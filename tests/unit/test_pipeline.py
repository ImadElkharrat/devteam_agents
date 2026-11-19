"""Unit tests for devteam.pipeline (wiring factory, Phase 8)."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from devteam.config import LLMConfig, LLMProvider, Settings
from devteam.datasets.baxbench import BaxBenchScenario
from devteam.memory.store import MemoryStore
from devteam.pipeline import (
    build_default_agents,
    create_orchestrator,
    resolve_baxbench_scenario,
    run_pipeline,
)
from devteam.protocol.messages import AgentName

if TYPE_CHECKING:
    from pathlib import Path


def _fake_settings(tmp_path: Path) -> Settings:
    return Settings(
        llm=LLMConfig(provider=LLMProvider.FAKE),
        judge=LLMConfig(provider=LLMProvider.FAKE),
        project_root=tmp_path,
        workspaces_dir=tmp_path / "workspaces",
        data_dir=tmp_path / "data",
    )


def test_resolve_baxbench_scenario_found() -> None:
    # Resolves from existing data/baxbench_fastapi_scenarios.csv
    scenario = resolve_baxbench_scenario("ClickCount-Python-FastAPI")
    assert isinstance(scenario, BaxBenchScenario)
    assert "ClickCount" in scenario.task_id
    assert scenario.api_specification is not None


def test_resolve_baxbench_scenario_not_found() -> None:
    with pytest.raises(ValueError, match="not found"):
        resolve_baxbench_scenario("NonExistentScenario-999")


def test_build_default_agents(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "test.db")
    settings = _fake_settings(tmp_path)
    agents = build_default_agents(store, tmp_path, settings=settings)
    assert len(agents) == 6
    assert AgentName.ANALYST in agents
    assert AgentName.ARCHITECT in agents
    assert AgentName.DEVELOPER in agents
    assert AgentName.TESTER in agents
    assert AgentName.SECURITY in agents
    assert AgentName.DEVOPS in agents


def test_create_orchestrator(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "test.db")
    settings = _fake_settings(tmp_path)
    orch = create_orchestrator(settings=settings, memory=store, human_review=True)
    assert orch is not None
    assert orch.memory is store
    assert orch.human_review is True


def test_run_pipeline_validation_error(tmp_path: Path) -> None:
    settings = _fake_settings(tmp_path)
    with pytest.raises(ValueError, match="Either a natural language request or --baxbench-id"):
        run_pipeline(request=None, baxbench_id=None, settings=settings)


def test_run_pipeline_with_mock_orchestrator(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "test.db")
    mock_orch = MagicMock()
    mock_orch.run.return_value = {
        "run_id": str(uuid4()),
        "status": "completed",
    }

    orch, state = run_pipeline(
        request="Create a student management API",
        orchestrator=mock_orch,
        memory=store,
    )
    assert orch is mock_orch
    assert state["status"] == "completed"
    assert mock_orch.run.called
