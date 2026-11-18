"""Unit tests for BaseAgent: prompt loading, run loop, validation-retry, decision logging."""

from __future__ import annotations

import json
from pathlib import Path
from typing import ClassVar

import pytest

from devteam.agents.base import AgentContext, AgentResult, BaseAgent
from devteam.config import LLMConfig, LLMProvider
from devteam.llm.client import FakeLLM, LLMClient
from devteam.memory.store import MemoryStore
from devteam.protocol.artifacts import (
    Artifact,
    ArtifactKind,
    Specification,
)
from devteam.protocol.messages import AgentName

FIXTURES = Path(__file__).parent.parent / "fixtures" / "llm_recordings"


# ---------------------------------------------------------------------------
# Concrete test agent (inherits BaseAgent)
# ---------------------------------------------------------------------------


class StubAgent(BaseAgent):
    """Minimal concrete agent for testing BaseAgent mechanics."""

    name: ClassVar[str] = AgentName.ANALYST  # reuses analyst prompt file
    output_schema: ClassVar[type[Artifact]] = Specification

    def _build_user_prompt(self, ctx: AgentContext) -> str:
        return f"Test prompt for run {ctx.run_id}"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_llm_client(responses: list) -> LLMClient:
    config = LLMConfig(provider=LLMProvider.FAKE, max_retries=2)
    client = LLMClient(config)
    client.model = FakeLLM(responses=responses)
    return client


def _load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _valid_spec_dict() -> dict:
    return _load_fixture("analyst_students_api.json")


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestSystemPromptLoading:
    def test_loads_existing_prompt(self, tmp_path: Path) -> None:
        """BaseAgent loads the system prompt from the prompts directory."""
        llm = _make_llm_client([_valid_spec_dict()])
        store = MemoryStore(tmp_path / "mem.db")
        agent = StubAgent(llm, store)
        assert len(agent._system_prompt) > 0
        assert "Analyst" in agent._system_prompt

    def test_missing_prompt_raises(self, tmp_path: Path) -> None:
        """FileNotFoundError if the prompt markdown file does not exist."""

        class BadAgent(BaseAgent):
            name: ClassVar[str] = "nonexistent_agent"
            output_schema: ClassVar[type[Artifact]] = Specification

            def _build_user_prompt(self, ctx: AgentContext) -> str:
                return "nope"

        llm = _make_llm_client(["hi"])
        store = MemoryStore(tmp_path / "mem.db")
        with pytest.raises(FileNotFoundError, match=r"nonexistent_agent_system\.md"):
            BadAgent(llm, store)


class TestRunLoop:
    def test_run_stores_artifact_and_returns_result(self, tmp_path: Path) -> None:
        """Happy path: LLM returns valid output → artifact stored in memory."""
        spec_dict = _valid_spec_dict()
        llm = _make_llm_client([spec_dict])
        store = MemoryStore(tmp_path / "mem.db")
        run_id = store.create_run("test request")

        # StubAgent doesn't read from memory in _build_user_prompt, so no
        # UserRequest is needed.
        agent = StubAgent(llm, store)
        result = agent.run(AgentContext(run_id=run_id))

        assert isinstance(result, AgentResult)
        assert isinstance(result.artifact, Specification)
        assert result.artifact.title == "Student Management API"

        # Verify it was persisted
        stored = store.get_latest(run_id, ArtifactKind.SPECIFICATION)
        assert stored is not None
        assert stored.ref.version == 1


class TestPostValidationRetry:
    def test_post_validate_retries_on_failure(self, tmp_path: Path) -> None:
        """If _post_validate raises ValueError, run() retries with error feedback."""
        call_count = 0

        class RetryAgent(BaseAgent):
            name: ClassVar[str] = AgentName.ANALYST
            output_schema: ClassVar[type[Artifact]] = Specification

            def _build_user_prompt(self, ctx: AgentContext) -> str:
                return "test"

            def _post_validate(self, artifact: Artifact, ctx: AgentContext) -> Artifact:
                nonlocal call_count
                call_count += 1
                if call_count == 1:
                    raise ValueError("Missing something important")
                return artifact

        llm = _make_llm_client([_valid_spec_dict(), _valid_spec_dict()])
        store = MemoryStore(tmp_path / "mem.db")
        run_id = store.create_run("test")
        agent = RetryAgent(llm, store)

        result = agent.run(AgentContext(run_id=run_id))
        assert call_count == 2
        assert isinstance(result.artifact, Specification)

    def test_post_validate_exhausts_retries(self, tmp_path: Path) -> None:
        """If _post_validate always fails, ValueError propagates after max_retries."""

        class AlwaysFailAgent(BaseAgent):
            name: ClassVar[str] = AgentName.ANALYST
            output_schema: ClassVar[type[Artifact]] = Specification

            def _build_user_prompt(self, ctx: AgentContext) -> str:
                return "test"

            def _post_validate(self, artifact: Artifact, ctx: AgentContext) -> Artifact:
                raise ValueError("Always fails")

        llm = _make_llm_client([_valid_spec_dict()])
        store = MemoryStore(tmp_path / "mem.db")
        run_id = store.create_run("test")
        agent = AlwaysFailAgent(llm, store)

        with pytest.raises(ValueError, match="Always fails"):
            agent.run(AgentContext(run_id=run_id))


class TestDecisionLogging:
    def test_log_decisions_called(self, tmp_path: Path) -> None:
        """_log_decisions hook is called and summaries are in the result."""
        logged: list[str] = []

        class LoggingAgent(BaseAgent):
            name: ClassVar[str] = AgentName.ANALYST
            output_schema: ClassVar[type[Artifact]] = Specification

            def _build_user_prompt(self, ctx: AgentContext) -> str:
                return "test"

            def _log_decisions(self, run_id, artifact) -> list[str]:
                logged.append("called")
                return ["decision-1", "decision-2"]

        llm = _make_llm_client([_valid_spec_dict()])
        store = MemoryStore(tmp_path / "mem.db")
        run_id = store.create_run("test")
        agent = LoggingAgent(llm, store)

        result = agent.run(AgentContext(run_id=run_id))
        assert logged == ["called"]
        assert result.decisions == ["decision-1", "decision-2"]
