"""Golden tests for the Analyst agent using recorded LLM responses."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from devteam.agents.analyst import AnalystAgent
from devteam.agents.base import AgentContext, AgentResult
from devteam.config import LLMConfig, LLMProvider
from devteam.llm.client import FakeLLM, LLMClient
from devteam.memory.store import MemoryStore
from devteam.protocol.artifacts import Specification, UserRequest
from devteam.protocol.messages import AgentName, DecisionCategory

FIXTURES = Path(__file__).parent.parent / "fixtures" / "llm_recordings"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _make_analyst(responses: list, store: MemoryStore) -> AnalystAgent:
    config = LLMConfig(provider=LLMProvider.FAKE, max_retries=2)
    client = LLMClient(config)
    client.model = FakeLLM(responses=responses)
    return AnalystAgent(client, store)


def _seed_user_request(
    store: MemoryStore,
    run_id,
    text: str = "Create a student management API",
) -> None:
    request = UserRequest(text=text)
    store.put_artifact(run_id, request, AgentName.ORCHESTRATOR)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestAnalystGoldenPath:
    """Tests using the recorded students-API response."""

    def test_produces_valid_specification(self, tmp_path: Path) -> None:
        """Analyst produces a valid Specification from a UserRequest."""
        store = MemoryStore(tmp_path / "mem.db")
        run_id = store.create_run("Create a student management API")
        _seed_user_request(store, run_id)

        recorded = _load_fixture("analyst_students_api.json")
        agent = _make_analyst([recorded], store)

        result = agent.run(AgentContext(run_id=run_id))

        assert isinstance(result, AgentResult)
        spec = result.artifact
        assert isinstance(spec, Specification)
        assert spec.title == "Student Management API"

        # Has functional requirements with unique IDs
        fr_ids = [r.id for r in spec.functional_requirements]
        assert len(fr_ids) >= 5
        assert len(fr_ids) == len(set(fr_ids))

        # Every FR has at least one acceptance criterion
        for fr in spec.functional_requirements:
            assert len(fr.acceptance_criteria) >= 1

        # Has non-functional requirements
        assert len(spec.non_functional_requirements) >= 1

        # Has entities
        assert len(spec.entities) >= 1
        assert any(e.name == "Student" for e in spec.entities)

    def test_artifact_is_persisted_in_memory(self, tmp_path: Path) -> None:
        """The Specification is stored in MemoryStore after run."""
        store = MemoryStore(tmp_path / "mem.db")
        run_id = store.create_run("Create a student management API")
        _seed_user_request(store, run_id)

        recorded = _load_fixture("analyst_students_api.json")
        agent = _make_analyst([recorded], store)
        agent.run(AgentContext(run_id=run_id))

        stored = store.get_latest(run_id, Specification)
        assert stored is not None
        assert stored.ref.version == 1
        assert stored.created_by == AgentName.ANALYST

    def test_assumptions_logged_as_decisions(self, tmp_path: Path) -> None:
        """Each assumption in the Specification is logged as a Decision."""
        store = MemoryStore(tmp_path / "mem.db")
        run_id = store.create_run("Create a student management API")
        _seed_user_request(store, run_id)

        recorded = _load_fixture("analyst_students_api.json")
        agent = _make_analyst([recorded], store)
        result = agent.run(AgentContext(run_id=run_id))

        decisions = store.get_decisions(run_id, agent=AgentName.ANALYST)
        spec = result.artifact
        assert isinstance(spec, Specification)
        assert len(decisions) == len(spec.assumptions)
        assert all(d.category == DecisionCategory.ASSUMPTION for d in decisions)

        # Decision summaries match assumptions
        decision_summaries = {d.summary for d in decisions}
        for assumption in spec.assumptions:
            assert assumption in decision_summaries


class TestAnalystWithFeedback:
    def test_feedback_included_in_prompt(self, tmp_path: Path) -> None:
        """When feedback is provided, it appears in the user prompt."""
        store = MemoryStore(tmp_path / "mem.db")
        run_id = store.create_run("Create a student management API")
        _seed_user_request(store, run_id)

        recorded = _load_fixture("analyst_students_api.json")
        agent = _make_analyst([recorded], store)

        ctx = AgentContext(
            run_id=run_id,
            feedback="Missing requirement for email validation format.",
        )
        # We can verify the prompt contains feedback by checking the agent's
        # _build_user_prompt directly
        prompt = agent._build_user_prompt(ctx)
        assert "Missing requirement for email validation format." in prompt
        assert "Feedback from downstream agent" in prompt

    def test_technical_constraints_in_prompt(self, tmp_path: Path) -> None:
        """BaxBench technical_constraints appear in the prompt via ctx.extra."""
        store = MemoryStore(tmp_path / "mem.db")
        run_id = store.create_run("Click tracking service")
        _seed_user_request(store, run_id, text="Click tracking service")

        recorded = _load_fixture("analyst_students_api.json")
        agent = _make_analyst([recorded], store)

        ctx = AgentContext(
            run_id=run_id,
            extra={"technical_constraints": "Use SQLite at /data/clicks.db, serve on port 8080"},
        )
        prompt = agent._build_user_prompt(ctx)
        assert "Technical Constraints" in prompt
        assert "SQLite at /data/clicks.db" in prompt


class TestAnalystErrors:
    def test_no_user_request_raises(self, tmp_path: Path) -> None:
        """ValueError if no UserRequest is in memory for the run."""
        store = MemoryStore(tmp_path / "mem.db")
        run_id = store.create_run("empty run")

        recorded = _load_fixture("analyst_students_api.json")
        agent = _make_analyst([recorded], store)

        with pytest.raises(ValueError, match="No UserRequest found"):
            agent.run(AgentContext(run_id=run_id))
