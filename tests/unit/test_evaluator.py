"""Tests for the Evaluator, the LLM judge and the report generator."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import ValidationError

from devteam.agents.developer import render_requirements
from devteam.config import LLMConfig, LLMProvider
from devteam.evaluation.evaluator import (
    DIMENSION_OWNERS,
    Evaluator,
    loop_history_from_memory,
    recommend_route,
)
from devteam.evaluation.judge import Criterion, Judge, JudgeVerdict
from devteam.evaluation.metrics import WEIGHTS
from devteam.evaluation.report import render_markdown, write_report
from devteam.llm.client import FakeLLM, LLMClient
from devteam.memory.store import MemoryStore
from devteam.memory.workspace import Workspace
from devteam.protocol.artifacts import (
    DeploymentPackage,
    Design,
    EvaluationReport,
    SecurityReport,
    Specification,
    TestCaseResult,
    TestOutcome,
    TestReport,
)
from devteam.protocol.messages import AgentName, Decision, DecisionCategory

if TYPE_CHECKING:
    from uuid import UUID

FIXTURES = Path(__file__).parent.parent / "fixtures" / "llm_recordings"

VERDICT = {
    "scores": [
        {
            "criterion": "design_quality",
            "score": 5,
            "justification": "Clean router/service/repo layers.",
        },
        {"criterion": "code_readability", "score": 4, "justification": "Small typed functions."},
        {"criterion": "spec_faithfulness", "score": 4, "justification": "FR-001..FR-007 done."},
        {"criterion": "error_handling", "score": 5, "justification": "404/409/422 handled."},
    ],
    "summary": "Solid implementation.",
}


def _fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def fake_client(responses: list) -> LLMClient:
    client = LLMClient(LLMConfig(provider=LLMProvider.FAKE, model="judge-model", max_retries=1))
    client.model = FakeLLM(responses=responses)
    return client


@pytest.fixture
def run(tmp_path: Path) -> tuple[MemoryStore, UUID, Path]:
    """A completed run of the reference students app, all artifacts stored."""
    store = MemoryStore(tmp_path / "mem.db")
    run_id = store.create_run("Create a student management API")
    store.put_artifact(
        run_id,
        Specification.model_validate(_fixture("analyst_students_api.json")),
        AgentName.ANALYST,
    )
    design = Design.model_validate(_fixture("architect_students_api.json"))
    store.put_artifact(run_id, design, AgentName.ARCHITECT)
    ws = Workspace(tmp_path / "workspaces", run_id)
    ws.write_file("requirements.txt", render_requirements(design))
    for path, content in _fixture("developer_students_api.json")["files"].items():
        ws.write_file(path, content)
    for f in _fixture("devops_students_api.json")["files"]:
        ws.write_file(f["path"], f["content"])
    tests = TestReport(
        coverage_percent=91,
        results=[
            TestCaseResult(
                name=f"test_fr00{i}", outcome=TestOutcome.PASSED, requirement_ids=[f"FR-00{i}"]
            )
            for i in range(1, 8)
        ],
    )
    store.put_artifact(run_id, tests, AgentName.TESTER)
    store.put_artifact(run_id, SecurityReport(verdict="pass"), AgentName.SECURITY)
    store.put_artifact(
        run_id,
        DeploymentPackage(files=["Dockerfile"], build_succeeded=True, smoke_test_passed=True),
        AgentName.DEVOPS,
    )
    return store, run_id, tmp_path / "workspaces"


# ---------------------------------------------------------------------------
# Evaluator
# ---------------------------------------------------------------------------


class TestEvaluator:
    def test_reference_run_scores_100(self, run: tuple) -> None:
        store, run_id, ws_dir = run
        report = Evaluator(store, ws_dir).evaluate(run_id)

        assert [d.name for d in report.dimensions] == list(WEIGHTS)
        assert report.total_score == 100
        assert report.passed
        assert all(row.covered for row in report.traceability)
        assert recommend_route(report) is None
        assert store.latest(run_id, EvaluationReport) == report
        decision = store.get_decisions(run_id, agent=AgentName.EVALUATOR)[0]
        assert decision.summary.startswith("Score 100.0/100")

    def test_missing_artifacts_lower_the_score(self, tmp_path: Path) -> None:
        store = MemoryStore(tmp_path / "m.db")
        run_id = store.create_run("x")
        Workspace(tmp_path / "w", run_id).write_file("app/main.py", "x = 1\n")
        report = Evaluator(store, tmp_path / "w").evaluate(run_id)
        assert report.total_score < 30
        assert not report.passed
        assert recommend_route(report) in set(DIMENSION_OWNERS.values())

    def test_weakest_dimension_routes_to_owner(self, run: tuple) -> None:
        store, run_id, ws_dir = run
        store.put_artifact(
            run_id,
            DeploymentPackage(files=["Dockerfile"], build_succeeded=False),
            AgentName.DEVOPS,
        )
        Workspace(ws_dir, run_id).delete_file(".github/workflows/ci.yml")
        report = Evaluator(store, ws_dir, threshold=95).evaluate(run_id)
        assert report.weakest_dimension().name == "deployability"
        assert recommend_route(report) == AgentName.DEVOPS

    def test_loop_history_from_decisions(self, run: tuple) -> None:
        store, run_id, ws_dir = run
        for n in (1, 2):
            store.log_decision(
                Decision(
                    run_id=run_id,
                    agent=AgentName.TESTER,
                    category=DecisionCategory.LOOP_TRIGGER,
                    summary=f"Feedback sent to developer (tester->developer #{n}): tests failed",
                ),
            )
        assert loop_history_from_memory(store, run_id) == {"tester->developer": 2}
        report = Evaluator(store, ws_dir).evaluate(run_id)
        assert report.loop_history == {"tester->developer": 2}
        assert report.process_metrics["total_loops"] == 2

    def test_explicit_process_metrics(self, run: tuple) -> None:
        store, run_id, ws_dir = run
        report = Evaluator(store, ws_dir).evaluate(
            run_id,
            loop_history={"security->developer": 1},
            process_metrics={"tokens_total": 1234, "duration_s": 12.5},
        )
        assert report.process_metrics == {
            "tokens_total": 1234,
            "duration_s": 12.5,
            "total_loops": 1,
        }

    def test_judge_scores_are_separate_from_total(self, run: tuple) -> None:
        store, run_id, ws_dir = run
        judge = Judge(fake_client([VERDICT]))
        evaluator = Evaluator(store, ws_dir, judge=judge)
        report = evaluator.evaluate(run_id)
        assert report.judge_scores == {
            "design_quality": 5,
            "code_readability": 4,
            "spec_faithfulness": 4,
            "error_handling": 5,
        }
        assert report.total_score == 100  # unaffected by the judge
        assert evaluator.last_verdict is not None
        assert evaluator.last_verdict.mean == 4.5

    def test_judge_failure_does_not_fail_evaluation(self, run: tuple) -> None:
        store, run_id, ws_dir = run
        judge = Judge(fake_client(['{"scores": []}']))  # invalid: criteria missing
        report = Evaluator(store, ws_dir, judge=judge).evaluate(run_id)
        assert report.judge_scores == {}
        assert report.total_score == 100


# ---------------------------------------------------------------------------
# Judge
# ---------------------------------------------------------------------------


class TestJudge:
    def test_verdict_requires_every_criterion_once(self) -> None:
        partial = {"scores": VERDICT["scores"][:3]}
        with pytest.raises(ValidationError, match="exactly once"):
            JudgeVerdict.model_validate(partial)
        doubled = {"scores": [*VERDICT["scores"], VERDICT["scores"][0]]}
        with pytest.raises(ValidationError):
            JudgeVerdict.model_validate(doubled)

    def test_score_range(self) -> None:
        bad = json.loads(json.dumps(VERDICT))
        bad["scores"][0]["score"] = 7
        with pytest.raises(ValidationError):
            JudgeVerdict.model_validate(bad)

    def test_prompt_contents(self, run: tuple) -> None:
        store, run_id, ws_dir = run
        judge = Judge(fake_client([]))
        prompt = judge.build_prompt(
            store.latest(run_id, Specification),
            store.latest(run_id, Design),
            Workspace(ws_dir, run_id),
        )
        assert "FR-001" in prompt
        assert "given " in prompt
        assert "### app/routers/students.py" in prompt
        assert "POST /students" in prompt
        assert judge.model_name == "fake/judge-model"

    def test_rubric_is_fixed_in_prompt_file(self) -> None:
        judge = Judge(fake_client([]))
        for criterion in Criterion:
            assert f"`{criterion.value}`" in judge._system_prompt


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


class TestReport_:  # noqa: N801 - avoid clashing with the TestReport artifact
    def test_markdown_sections(self, run: tuple) -> None:
        store, run_id, ws_dir = run
        evaluator = Evaluator(store, ws_dir, judge=Judge(fake_client([VERDICT])))
        report = evaluator.evaluate(run_id, process_metrics={"tokens_total": 10})
        text = render_markdown(
            report,
            run_id=run_id,
            request="Create a student management API",
            verdict=evaluator.last_verdict,
            judge_model="fake/judge-model",
            generator_model="fake/judge-model",
        )
        assert "**100.0 / 100** — ✅ PASSED" in text
        assert "| requirements_coverage | 20 | 100 |" in text
        assert "| FR-007 | ✅ | test_fr007 |" in text
        assert "_No backward loop was needed._" in text
        assert "Mean: **4.50 / 5**" in text
        assert "self-preference" in text  # same judge and generator model
        assert "| tokens_total | 10 |" in text

    def test_write_report(self, run: tuple, tmp_path: Path) -> None:
        store, run_id, ws_dir = run
        report = Evaluator(store, ws_dir).evaluate(run_id)
        out = write_report(report, tmp_path / "reports", run_id=run_id)
        assert out == tmp_path / "reports" / "runs" / str(run_id)
        payload = json.loads((out / "evaluation_report.json").read_text(encoding="utf-8"))
        assert payload["run_id"] == str(run_id)
        assert payload["total_score"] == 100
        assert "Judge not run" in (out / "evaluation_report.md").read_text(encoding="utf-8")
        # the generated project itself is not polluted
        assert not Workspace(ws_dir, run_id).exists("evaluation_report.md")
