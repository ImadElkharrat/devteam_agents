"""Golden tests for the Architect agent using recorded LLM responses."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from devteam.agents.architect import ArchitectAgent
from devteam.agents.base import AgentContext, AgentResult
from devteam.config import LLMConfig, LLMProvider
from devteam.llm.client import FakeLLM, LLMClient
from devteam.memory.store import MemoryStore
from devteam.protocol.artifacts import Design, Specification
from devteam.protocol.messages import AgentName, DecisionCategory

FIXTURES = Path(__file__).parent.parent / "fixtures" / "llm_recordings"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _make_architect(responses: list, store: MemoryStore, max_retries: int = 2) -> ArchitectAgent:
    config = LLMConfig(provider=LLMProvider.FAKE, max_retries=max_retries)
    client = LLMClient(config)
    client.model = FakeLLM(responses=responses)
    return ArchitectAgent(client, store)


def _seed_specification(store: MemoryStore, run_id) -> None:
    """Store a valid Specification so the Architect can read it."""
    spec_dict = _load_fixture("analyst_students_api.json")
    spec = Specification.model_validate(spec_dict)
    store.put_artifact(run_id, spec, AgentName.ANALYST)


def _design_without_health() -> dict:
    """Return a Design dict with the GET /health endpoint removed."""
    design = _load_fixture("architect_students_api.json")
    design["api_contract"] = [
        ep
        for ep in design["api_contract"]
        if not (ep["method"] == "GET" and ep["path"] == "/health")
    ]
    return design


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestArchitectGoldenPath:
    """Tests using the recorded students-API design response."""

    def test_produces_valid_design(self, tmp_path: Path) -> None:
        """Architect produces a valid Design from a Specification."""
        store = MemoryStore(tmp_path / "mem.db")
        run_id = store.create_run("Create a student management API")
        _seed_specification(store, run_id)

        recorded = _load_fixture("architect_students_api.json")
        agent = _make_architect([recorded], store)

        result = agent.run(AgentContext(run_id=run_id))

        assert isinstance(result, AgentResult)
        design = result.artifact
        assert isinstance(design, Design)
        assert "Layered" in design.architecture_style

    def test_design_includes_health_endpoint(self, tmp_path: Path) -> None:
        """Every design must include GET /health."""
        store = MemoryStore(tmp_path / "mem.db")
        run_id = store.create_run("Create a student management API")
        _seed_specification(store, run_id)

        recorded = _load_fixture("architect_students_api.json")
        agent = _make_architect([recorded], store)
        result = agent.run(AgentContext(run_id=run_id))
        design = result.artifact
        assert isinstance(design, Design)

        health_endpoints = [
            e for e in design.api_contract if e.method == "GET" and e.path == "/health"
        ]
        assert len(health_endpoints) == 1
        assert 200 in health_endpoints[0].status_codes

    def test_design_traces_requirements(self, tmp_path: Path) -> None:
        """Design elements reference requirement IDs from the Specification."""
        store = MemoryStore(tmp_path / "mem.db")
        run_id = store.create_run("Create a student management API")
        _seed_specification(store, run_id)

        recorded = _load_fixture("architect_students_api.json")
        agent = _make_architect([recorded], store)
        result = agent.run(AgentContext(run_id=run_id))
        design = result.artifact
        assert isinstance(design, Design)

        # Collect all referenced requirement IDs from traced elements
        ref_ids = design.referenced_requirement_ids()
        assert len(ref_ids) > 0

        # Key business requirement IDs should be referenced
        for rid in ("FR-001", "FR-002", "FR-003", "NFR-001"):
            assert rid in ref_ids, f"{rid} not referenced in design"

    def test_artifact_is_persisted_in_memory(self, tmp_path: Path) -> None:
        """The Design is stored in MemoryStore after run."""
        store = MemoryStore(tmp_path / "mem.db")
        run_id = store.create_run("Create a student management API")
        _seed_specification(store, run_id)

        recorded = _load_fixture("architect_students_api.json")
        agent = _make_architect([recorded], store)
        agent.run(AgentContext(run_id=run_id))

        stored = store.get_latest(run_id, Design)
        assert stored is not None
        assert stored.ref.version == 1
        assert stored.created_by == AgentName.ARCHITECT

    def test_adrs_logged_as_decisions(self, tmp_path: Path) -> None:
        """Each ADR in the Design is logged as a Decision."""
        store = MemoryStore(tmp_path / "mem.db")
        run_id = store.create_run("Create a student management API")
        _seed_specification(store, run_id)

        recorded = _load_fixture("architect_students_api.json")
        agent = _make_architect([recorded], store)
        result = agent.run(AgentContext(run_id=run_id))

        design = result.artifact
        assert isinstance(design, Design)

        decisions = store.get_decisions(run_id, agent=AgentName.ARCHITECT)
        assert len(decisions) == len(design.decisions)
        assert all(d.category == DecisionCategory.DESIGN for d in decisions)

        # Decision summaries contain ADR IDs
        for d in decisions:
            assert d.summary.startswith("ADR-")

    def test_file_manifest_has_entries(self, tmp_path: Path) -> None:
        """The Design has a non-empty file manifest."""
        store = MemoryStore(tmp_path / "mem.db")
        run_id = store.create_run("Create a student management API")
        _seed_specification(store, run_id)

        recorded = _load_fixture("architect_students_api.json")
        agent = _make_architect([recorded], store)
        result = agent.run(AgentContext(run_id=run_id))
        design = result.artifact
        assert isinstance(design, Design)

        assert len(design.file_manifest) >= 5
        paths = [f.path for f in design.file_manifest]
        assert "app/main.py" in paths


class TestArchitectHealthValidation:
    """Tests for the mandatory GET /health post-validation."""

    def test_missing_health_raises_on_exhausted_retries(self, tmp_path: Path) -> None:
        """ValueError if LLM consistently omits GET /health."""
        store = MemoryStore(tmp_path / "mem.db")
        run_id = store.create_run("Create a student management API")
        _seed_specification(store, run_id)

        no_health = _design_without_health()
        agent = _make_architect([no_health], store, max_retries=1)

        with pytest.raises(ValueError, match="GET /health"):
            agent.run(AgentContext(run_id=run_id))

    def test_missing_health_recovered_on_retry(self, tmp_path: Path) -> None:
        """If first response lacks /health but second includes it, agent succeeds."""
        store = MemoryStore(tmp_path / "mem.db")
        run_id = store.create_run("Create a student management API")
        _seed_specification(store, run_id)

        no_health = _design_without_health()
        with_health = _load_fixture("architect_students_api.json")
        agent = _make_architect([no_health, with_health], store, max_retries=2)

        result = agent.run(AgentContext(run_id=run_id))
        design = result.artifact
        assert isinstance(design, Design)
        assert any(e.method == "GET" and e.path == "/health" for e in design.api_contract)


class TestArchitectContractMode:
    """Tests for strict_contract mode and reference_openapi handling."""

    def test_strict_contract_in_prompt(self, tmp_path: Path) -> None:
        """When strict_contract=True, the prompt includes contract mode instructions."""
        store = MemoryStore(tmp_path / "mem.db")
        run_id = store.create_run("BaxBench scenario")
        _seed_specification(store, run_id)

        recorded = _load_fixture("architect_students_api.json")
        agent = _make_architect([recorded], store)

        ctx = AgentContext(
            run_id=run_id,
            extra={
                "strict_contract": True,
                "reference_openapi": (
                    "openapi: '3.0.0'\npaths:\n  /students:\n    get:\n      summary: List"
                ),
            },
        )
        prompt = agent._build_user_prompt(ctx)
        assert "CONTRACT MODE" in prompt
        assert "strict_contract=True" in prompt
        assert "openapi: '3.0.0'" in prompt

    def test_reference_openapi_guidance_mode(self, tmp_path: Path) -> None:
        """When reference_openapi is provided without strict_contract, it's guidance only."""
        store = MemoryStore(tmp_path / "mem.db")
        run_id = store.create_run("BaxBench scenario")
        _seed_specification(store, run_id)

        recorded = _load_fixture("architect_students_api.json")
        agent = _make_architect([recorded], store)

        ctx = AgentContext(
            run_id=run_id,
            extra={"reference_openapi": "openapi: '3.0.0'\npaths: {}"},
        )
        prompt = agent._build_user_prompt(ctx)
        assert "guidance, not strict" in prompt
        assert "CONTRACT MODE" not in prompt

    def test_feedback_included_in_prompt(self, tmp_path: Path) -> None:
        """Feedback from downstream is appended to the prompt."""
        store = MemoryStore(tmp_path / "mem.db")
        run_id = store.create_run("Create a student management API")
        _seed_specification(store, run_id)

        recorded = _load_fixture("architect_students_api.json")
        agent = _make_architect([recorded], store)

        ctx = AgentContext(
            run_id=run_id,
            feedback="Design infeasible: auth table missing.",
        )
        prompt = agent._build_user_prompt(ctx)
        assert "Design infeasible: auth table missing." in prompt
        assert "Feedback from downstream agent" in prompt


class TestArchitectErrors:
    def test_no_specification_raises(self, tmp_path: Path) -> None:
        """ValueError if no Specification is in memory for the run."""
        store = MemoryStore(tmp_path / "mem.db")
        run_id = store.create_run("empty run")

        recorded = _load_fixture("architect_students_api.json")
        agent = _make_architect([recorded], store)

        with pytest.raises(ValueError, match="No Specification found"):
            agent.run(AgentContext(run_id=run_id))
