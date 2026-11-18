"""Unit tests for the Tester agent (``devteam.agents.tester``).

All LLM calls use :class:`FakeLLM` and all sandbox calls are mocked.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from devteam.agents.base import AgentContext
from devteam.agents.tester import (
    FailureAnalysis,
    FailureClassifications,
    GeneratedTestFile,
    GeneratedTestSuite,
    TesterAgent,
    _pytest_to_test_outcome,
    extract_requirement_ids,
)
from devteam.config import LLMConfig, LLMProvider
from devteam.llm.client import FakeLLM, LLMClient
from devteam.memory.store import MemoryStore
from devteam.memory.workspace import Workspace
from devteam.protocol.artifacts import (
    AcceptanceCriterion,
    CodeBundle,
    Column,
    DataEntity,
    Dependency,
    Design,
    Endpoint,
    EntityField,
    FailureClassification,
    FileAction,
    FileChange,
    FileSpec,
    FunctionalRequirement,
    NonFunctionalRequirement,
    Specification,
    Table,
    TestOutcome,
    TestReport,
)
from devteam.protocol.messages import AgentName
from devteam.tools.sandbox import PytestResult, SandboxConfig, TestCaseDetail

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

FIXTURE_DIR = Path(__file__).parent.parent / "fixtures" / "llm_recordings"
FIXTURE_DATA = json.loads((FIXTURE_DIR / "tester_students_api.json").read_text(encoding="utf-8"))


@pytest.fixture
def memory(tmp_path: Path) -> MemoryStore:
    return MemoryStore(tmp_path / "test.db")


@pytest.fixture
def run_id(memory: MemoryStore):
    return memory.create_run("Create a student management API")


@pytest.fixture
def sample_spec() -> Specification:
    return Specification(
        title="Student management API",
        summary="CRUD API to manage students.",
        functional_requirements=[
            FunctionalRequirement(
                id="FR-001",
                title="Create student",
                description="An authenticated user can create a student.",
                acceptance_criteria=[
                    AcceptanceCriterion(
                        given="a valid payload",
                        when="POST /students",
                        then="201 and the student is returned",
                    ),
                ],
            ),
            FunctionalRequirement(
                id="FR-002",
                title="Unique email",
                description="Two students cannot share an email.",
                acceptance_criteria=[
                    AcceptanceCriterion(
                        given="an existing email",
                        when="POST /students",
                        then="409",
                    ),
                ],
            ),
        ],
        non_functional_requirements=[
            NonFunctionalRequirement(
                id="NFR-001",
                category="security",
                description="Write operations require authentication.",
            ),
        ],
        entities=[
            DataEntity(
                name="Student",
                fields=[
                    EntityField(name="id", type="int"),
                    EntityField(name="email", type="str", unique=True),
                ],
            ),
        ],
        assumptions=["SQLite is acceptable for v1."],
    )


@pytest.fixture
def sample_design() -> Design:
    return Design(
        architecture_style="layered",
        file_manifest=[
            FileSpec(path="app/main.py", purpose="FastAPI app", requirement_ids=["FR-001"]),
            FileSpec(path="app/models.py", purpose="ORM models", requirement_ids=["FR-002"]),
        ],
        data_model=[
            Table(
                name="students",
                columns=[
                    Column(name="id", type="INTEGER", primary_key=True),
                    Column(name="email", type="TEXT", unique=True),
                ],
                requirement_ids=["FR-002"],
            ),
        ],
        api_contract=[
            Endpoint(
                method="POST",
                path="/students",
                summary="Create a student",
                status_codes={201: "Created", 409: "Email exists"},
                auth_required=True,
                requirement_ids=["FR-001", "NFR-001"],
            ),
            Endpoint(
                method="GET",
                path="/health",
                summary="Health check",
                status_codes={200: "OK"},
            ),
        ],
        dependencies=[Dependency(name="fastapi", version="0.115.0")],
    )


@pytest.fixture
def sample_code_bundle() -> CodeBundle:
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


def _seed_memory(
    memory: MemoryStore,
    run_id,
    spec: Specification,
    design: Design,
    code_bundle: CodeBundle,
) -> None:
    """Store spec, design, and code bundle in memory for the tester to read."""
    memory.put_artifact(run_id, spec, AgentName.ANALYST)
    memory.put_artifact(run_id, design, AgentName.ARCHITECT)
    memory.put_artifact(run_id, code_bundle, AgentName.DEVELOPER)


@pytest.fixture
def setup_env(
    memory: MemoryStore,
    run_id,
    sample_spec: Specification,
    sample_design: Design,
    tmp_path: Path,
):
    code_bundle = CodeBundle(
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
    _seed_memory(memory, run_id, sample_spec, sample_design, code_bundle)
    ws_dir = tmp_path / "workspaces"
    ws = Workspace(ws_dir, run_id)
    ws.write_file("app/main.py", "# app")
    return memory, run_id, ws_dir, ws


# ---------------------------------------------------------------------------
# extract_requirement_ids
# ---------------------------------------------------------------------------


class TestExtractRequirementIds:
    def test_fr_with_underscore(self):
        assert extract_requirement_ids("test_fr001_create_student") == ["FR-001"]

    def test_fr_with_dash(self):
        assert extract_requirement_ids("tests/test_api.py::test_fr-002_duplicate") == ["FR-002"]

    def test_nfr(self):
        assert extract_requirement_ids("test_nfr001_auth_required") == ["NFR-001"]

    def test_multiple_ids(self):
        ids = extract_requirement_ids("test_fr001_and_fr002")
        assert "FR-001" in ids
        assert "FR-002" in ids

    def test_no_match(self):
        assert extract_requirement_ids("test_health_endpoint") == []

    def test_case_insensitive(self):
        assert extract_requirement_ids("test_FR001_something") == ["FR-001"]


# ---------------------------------------------------------------------------
# _pytest_to_test_outcome
# ---------------------------------------------------------------------------


class TestPytestToTestOutcome:
    def test_passed(self):
        assert _pytest_to_test_outcome("passed") == TestOutcome.PASSED

    def test_failed(self):
        assert _pytest_to_test_outcome("failed") == TestOutcome.FAILED

    def test_skipped(self):
        assert _pytest_to_test_outcome("skipped") == TestOutcome.SKIPPED

    def test_error(self):
        assert _pytest_to_test_outcome("error") == TestOutcome.ERROR

    def test_unknown(self):
        assert _pytest_to_test_outcome("unknown") == TestOutcome.ERROR


# ---------------------------------------------------------------------------
# LLM output schemas
# ---------------------------------------------------------------------------


class TestGeneratedTestSuite:
    def test_valid(self):
        suite = GeneratedTestSuite(
            files=[GeneratedTestFile(path="tests/test_a.py", content="pass")],
            notes="ok",
        )
        assert len(suite.files) == 1

    def test_empty_files_rejected(self):
        with pytest.raises(ValidationError):
            GeneratedTestSuite(files=[], notes="empty")


class TestFailureClassifications:
    def test_valid(self):
        fc = FailureClassifications(
            analyses=[
                FailureAnalysis(
                    test_name="t.py::test_x",
                    classification=FailureClassification.CODE_BUG,
                    reasoning="wrong status code",
                ),
            ],
        )
        assert len(fc.analyses) == 1

    def test_empty_allowed(self):
        fc = FailureClassifications(analyses=[])
        assert len(fc.analyses) == 0


# ---------------------------------------------------------------------------
# TesterAgent
# ---------------------------------------------------------------------------


class TestTesterAgentInit:
    def test_instantiation(self, memory: MemoryStore, tmp_path: Path):
        llm = LLMClient(LLMConfig(provider=LLMProvider.FAKE))
        agent = TesterAgent(llm, memory, tmp_path)
        assert agent.name == AgentName.TESTER

    def test_custom_sandbox_config(self, memory: MemoryStore, tmp_path: Path):
        llm = LLMClient(LLMConfig(provider=LLMProvider.FAKE))
        cfg = SandboxConfig(timeout_seconds=60, memory_mb=256)
        agent = TesterAgent(llm, memory, tmp_path, sandbox_config=cfg)
        assert agent.sandbox_config.timeout_seconds == 60


class TestBuildUserPrompt:
    def test_contains_acceptance_criteria(
        self,
        memory: MemoryStore,
        run_id,
        sample_spec: Specification,
        sample_design: Design,
        sample_code_bundle: CodeBundle,
    ):
        _seed_memory(memory, run_id, sample_spec, sample_design, sample_code_bundle)
        llm = LLMClient(LLMConfig(provider=LLMProvider.FAKE))
        agent = TesterAgent(llm, memory, Path("dummy"))
        ctx = AgentContext(run_id=run_id)
        prompt = agent._build_user_prompt(ctx)

        assert "FR-001" in prompt
        assert "FR-002" in prompt
        assert "NFR-001" in prompt
        assert "POST /students" in prompt
        assert "/health" in prompt
        assert "app.main:app" in prompt

    def test_includes_feedback(
        self,
        memory: MemoryStore,
        run_id,
        sample_spec: Specification,
        sample_design: Design,
        sample_code_bundle: CodeBundle,
    ):
        _seed_memory(memory, run_id, sample_spec, sample_design, sample_code_bundle)
        llm = LLMClient(LLMConfig(provider=LLMProvider.FAKE))
        agent = TesterAgent(llm, memory, Path("dummy"))
        ctx = AgentContext(run_id=run_id, feedback="Fix the duplicate test")
        prompt = agent._build_user_prompt(ctx)

        assert "Fix the duplicate test" in prompt


class TestTesterAgentRun:
    """Full run() test with FakeLLM and mocked sandbox."""

    @patch("devteam.agents.tester.run_tests_in_sandbox")
    def test_all_tests_pass(self, mock_sandbox, setup_env):
        memory, run_id, ws_dir, ws = setup_env

        # FakeLLM returns the test suite fixture
        test_suite_data = FIXTURE_DATA["test_generation"]
        fake_llm = FakeLLM(responses=[test_suite_data])
        llm = LLMClient(LLMConfig(provider=LLMProvider.FAKE))
        llm.model = fake_llm

        # Sandbox returns all-green
        mock_sandbox.return_value = PytestResult(
            exit_code=0,
            total=3,
            passed=3,
            failed=0,
            coverage_percent=85.0,
            test_cases=[
                TestCaseDetail(
                    nodeid="tests/test_students.py::test_health_endpoint",
                    outcome="passed",
                    duration_seconds=0.01,
                ),
                TestCaseDetail(
                    nodeid="tests/test_students.py::test_fr001_create_student_success",
                    outcome="passed",
                    duration_seconds=0.02,
                ),
                TestCaseDetail(
                    nodeid="tests/test_students.py::test_fr002_duplicate_email_rejected",
                    outcome="passed",
                    duration_seconds=0.03,
                ),
            ],
        )

        agent = TesterAgent(llm, memory, ws_dir)
        result = agent.run(AgentContext(run_id=run_id))

        assert isinstance(result.artifact, TestReport)
        report = result.artifact
        assert report.passed == 3
        assert report.failed == 0
        assert report.coverage_percent == 85.0
        assert report.is_green

        # Test files were written to workspace
        assert ws.exists("tests/conftest.py")
        assert ws.exists("tests/test_students.py")

    @patch("devteam.agents.tester.run_tests_in_sandbox")
    def test_with_code_bug(self, mock_sandbox, setup_env):
        memory, run_id, ws_dir, _ws = setup_env

        # FakeLLM: first call returns tests, second returns classifications
        test_suite_data = FIXTURE_DATA["test_generation"]
        classify_data = FIXTURE_DATA["failure_classification"]
        fake_llm = FakeLLM(responses=[test_suite_data, classify_data])
        llm = LLMClient(LLMConfig(provider=LLMProvider.FAKE))
        llm.model = fake_llm

        # Sandbox returns one failure
        mock_sandbox.return_value = PytestResult(
            exit_code=1,
            total=3,
            passed=2,
            failed=1,
            coverage_percent=75.0,
            test_cases=[
                TestCaseDetail(
                    nodeid="tests/test_students.py::test_health_endpoint",
                    outcome="passed",
                ),
                TestCaseDetail(
                    nodeid="tests/test_students.py::test_fr001_create_student_success",
                    outcome="passed",
                ),
                TestCaseDetail(
                    nodeid="tests/test_students.py::test_fr002_duplicate_email_rejected",
                    outcome="failed",
                    longrepr="assert 400 == 409",
                ),
            ],
        )

        agent = TesterAgent(llm, memory, ws_dir)
        result = agent.run(AgentContext(run_id=run_id))

        report = result.artifact
        assert isinstance(report, TestReport)
        assert report.failed == 1

        # Check the failure is classified
        failures = report.failures()
        assert len(failures) == 1
        assert failures[0].classification == FailureClassification.CODE_BUG

    @patch("devteam.agents.tester.run_tests_in_sandbox")
    def test_timeout_handling(self, mock_sandbox, setup_env):
        memory, run_id, ws_dir, _ws = setup_env

        test_suite_data = FIXTURE_DATA["test_generation"]
        fake_llm = FakeLLM(responses=[test_suite_data])
        llm = LLMClient(LLMConfig(provider=LLMProvider.FAKE))
        llm.model = fake_llm

        # Sandbox times out
        mock_sandbox.return_value = PytestResult(
            exit_code=-1,
            timed_out=True,
            raw_output="timed out",
        )

        agent = TesterAgent(llm, memory, ws_dir)
        result = agent.run(AgentContext(run_id=run_id))

        report = result.artifact
        assert isinstance(report, TestReport)
        assert "timed out" in report.raw_summary.lower()

    @patch("devteam.agents.tester.run_tests_in_sandbox")
    def test_requirement_traceability(self, mock_sandbox, setup_env):
        """Requirement IDs are extracted from test names into the report."""
        memory, run_id, ws_dir, _ws = setup_env

        test_suite_data = FIXTURE_DATA["test_generation"]
        fake_llm = FakeLLM(responses=[test_suite_data])
        llm = LLMClient(LLMConfig(provider=LLMProvider.FAKE))
        llm.model = fake_llm

        mock_sandbox.return_value = PytestResult(
            exit_code=0,
            total=3,
            passed=3,
            coverage_percent=90.0,
            test_cases=[
                TestCaseDetail(
                    nodeid="tests/test_students.py::test_health_endpoint",
                    outcome="passed",
                ),
                TestCaseDetail(
                    nodeid="tests/test_students.py::test_fr001_create_student_success",
                    outcome="passed",
                ),
                TestCaseDetail(
                    nodeid="tests/test_students.py::test_fr002_duplicate_email_rejected",
                    outcome="passed",
                ),
            ],
        )

        agent = TesterAgent(llm, memory, ws_dir)
        result = agent.run(AgentContext(run_id=run_id))
        report = result.artifact

        # FR-001 test should have FR-001 in requirement_ids
        fr001_test = next(r for r in report.results if "fr001" in r.name)
        assert "FR-001" in fr001_test.requirement_ids

        # FR-002 test should have FR-002
        fr002_test = next(r for r in report.results if "fr002" in r.name)
        assert "FR-002" in fr002_test.requirement_ids

        # Health test has no requirement IDs
        health_test = next(r for r in report.results if "health" in r.name)
        assert health_test.requirement_ids == []

    @patch("devteam.agents.tester.run_tests_in_sandbox")
    def test_artifact_stored_in_memory(self, mock_sandbox, setup_env):
        memory, run_id, ws_dir, _ws = setup_env

        test_suite_data = FIXTURE_DATA["test_generation"]
        fake_llm = FakeLLM(responses=[test_suite_data])
        llm = LLMClient(LLMConfig(provider=LLMProvider.FAKE))
        llm.model = fake_llm

        mock_sandbox.return_value = PytestResult(
            exit_code=0,
            total=1,
            passed=1,
            coverage_percent=90.0,
            test_cases=[TestCaseDetail(nodeid="t::test_ok", outcome="passed")],
        )

        agent = TesterAgent(llm, memory, ws_dir)
        agent.run(AgentContext(run_id=run_id))

        # Artifact is in memory
        stored = memory.latest(run_id, TestReport)
        assert stored is not None
        assert stored.coverage_percent == 90.0

        # Decision is logged
        decisions = memory.get_decisions(run_id, agent=AgentName.TESTER)
        assert len(decisions) == 1

    def test_missing_spec_raises(self, memory: MemoryStore, run_id, tmp_path: Path):
        llm = LLMClient(LLMConfig(provider=LLMProvider.FAKE))
        agent = TesterAgent(llm, memory, tmp_path)
        with pytest.raises(ValueError, match="No Specification"):
            agent.run(AgentContext(run_id=run_id))

    def test_missing_design_raises(
        self,
        memory: MemoryStore,
        run_id,
        sample_spec: Specification,
        tmp_path: Path,
    ):
        memory.put_artifact(run_id, sample_spec, AgentName.ANALYST)
        llm = LLMClient(LLMConfig(provider=LLMProvider.FAKE))
        agent = TesterAgent(llm, memory, tmp_path)
        with pytest.raises(ValueError, match="No Design"):
            agent.run(AgentContext(run_id=run_id))
