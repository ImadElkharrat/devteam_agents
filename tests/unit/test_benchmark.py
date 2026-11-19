"""Tests for the benchmark runner (pipeline stubbed: no LLM, no Docker)."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from devteam.agents.developer import render_requirements
from devteam.datasets.benchmark import BenchmarkCase, CaseSource, build_corpus, load_requests
from devteam.evaluation.benchmark import (
    BenchmarkRunner,
    PipelineResult,
    RunOutcome,
    render_summary,
    summarize,
)
from devteam.memory.store import MemoryStore, RunStatus
from devteam.memory.workspace import Workspace
from devteam.protocol.artifacts import (
    DeploymentPackage,
    Design,
    SecurityReport,
    Specification,
    TestCaseResult,
    TestOutcome,
    TestReport,
)
from devteam.protocol.messages import AgentName

if TYPE_CHECKING:
    from uuid import UUID

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures" / "llm_recordings"


def _fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class FakePipeline:
    """Simulates complete runs; `quality` controls how good each run is."""

    def __init__(self, memory: MemoryStore, ws_dir: Path, plan: dict[str, list[str]]) -> None:
        self.memory = memory
        self.ws_dir = ws_dir
        self.plan = {k: list(v) for k, v in plan.items()}  # case id -> ["good"|"bad"|"crash"]
        self.calls: list[str] = []

    def __call__(self, case: BenchmarkCase) -> PipelineResult:
        self.calls.append(case.id)
        kind = self.plan[case.id].pop(0)
        if kind == "crash":
            raise RuntimeError("LLM quota exceeded")
        run_id = self.memory.create_run(case.prompt)
        self._populate(run_id, good=kind == "good")
        return PipelineResult(
            run_id=run_id,
            status=RunStatus.COMPLETED.value if kind == "good" else RunStatus.PARTIAL.value,
            loop_history={} if kind == "good" else {"tester->developer": 3},
            tokens={"analyst": 100, "developer": 400},
        )

    def _populate(self, run_id: UUID, *, good: bool) -> None:
        m = self.memory
        m.put_artifact(
            run_id,
            Specification.model_validate(_fixture("analyst_students_api.json")),
            AgentName.ANALYST,
        )
        design = Design.model_validate(_fixture("architect_students_api.json"))
        m.put_artifact(run_id, design, AgentName.ARCHITECT)
        ws = Workspace(self.ws_dir, run_id)
        ws.write_file("requirements.txt", render_requirements(design))
        for path, content in _fixture("developer_students_api.json")["files"].items():
            ws.write_file(path, content)
        if not good:
            return  # pipeline stopped after the Developer
        for f in _fixture("devops_students_api.json")["files"]:
            ws.write_file(f["path"], f["content"])
        results = [
            TestCaseResult(name=f"t{i}", outcome=TestOutcome.PASSED, requirement_ids=[f"FR-00{i}"])
            for i in range(1, 8)
        ]
        m.put_artifact(run_id, TestReport(coverage_percent=90, results=results), AgentName.TESTER)
        m.put_artifact(run_id, SecurityReport(verdict="pass"), AgentName.SECURITY)
        m.put_artifact(
            run_id,
            DeploymentPackage(files=["Dockerfile"], build_succeeded=True, smoke_test_passed=True),
            AgentName.DEVOPS,
        )  # fmt: skip


def case(case_id: str) -> BenchmarkCase:
    return BenchmarkCase(
        id=case_id, source=CaseSource.DEVTEAM, name=case_id, prompt=f"Build {case_id}"
    )


@pytest.fixture
def env(tmp_path: Path) -> tuple[MemoryStore, Path, Path]:
    return MemoryStore(tmp_path / "m.db"), tmp_path / "ws", tmp_path / "reports"


def test_benchmark_end_to_end(env: tuple) -> None:
    memory, ws_dir, reports = env
    pipeline = FakePipeline(
        memory, ws_dir, {"a": ["good", "good"], "b": ["good", "bad"], "c": ["crash", "good"]}
    )
    runner = BenchmarkRunner(memory, ws_dir, reports, pipeline)
    out = runner.run([case("a"), case("b"), case("c")], repeats=2)

    assert pipeline.calls == ["a", "a", "b", "b", "c", "c"]
    payload = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert payload["repeats"] == 2
    summaries = {s["case_id"]: s for s in payload["summaries"]}
    assert summaries["a"]["success_rate"] == 1.0
    assert summaries["a"]["score_mean"] == 100
    assert summaries["a"]["score_std"] == 0
    assert summaries["b"]["success_rate"] == 0.5
    assert summaries["b"]["loops_mean"] == 1.5
    assert summaries["c"]["success_rate"] == 0.5  # the crash counts as a failed run
    assert summaries["a"]["tokens_mean"] == 500

    runs = payload["runs"]
    crashed = next(r for r in runs if r["case_id"] == "c" and r["repeat"] == 1)
    assert crashed["status"] == "failed"
    assert "LLM quota exceeded" in crashed["error"]
    assert crashed["score"] is None

    with (out / "results.csv").open(encoding="utf-8") as handle:
        assert len(list(csv.DictReader(handle))) == 6

    summary = (out / "summary.md").read_text(encoding="utf-8")
    assert "3 case(s) x 2 repeat(s) = 6 run(s)" in summary
    assert "| a | devteam | 2 | 100% | 100.0 ± 0.0 |" in summary
    assert "Overall success rate: **67%**" in summary

    # one evaluation report per evaluated run
    assert len(list((reports / "runs").iterdir())) == 5


def test_bad_run_is_scored_lower(env: tuple) -> None:
    memory, ws_dir, reports = env
    pipeline = FakePipeline(memory, ws_dir, {"x": ["bad"]})
    outcome = BenchmarkRunner(memory, ws_dir, reports, pipeline).run_once(case("x"), 1)
    assert outcome.score is not None
    assert outcome.score < 50
    assert not outcome.success
    assert outcome.loops == 3


def test_repeats_must_be_positive(env: tuple) -> None:
    memory, ws_dir, reports = env
    runner = BenchmarkRunner(memory, ws_dir, reports, FakePipeline(memory, ws_dir, {}))
    with pytest.raises(ValueError, match="repeats"):
        runner.run([case("a")], repeats=0)


def test_summary_helpers() -> None:
    outcomes = [
        RunOutcome(
            case_id="a",
            repeat=1,
            status="completed",
            score=80,
            passed=True,
            dimensions={"security": 100},
        ),
        RunOutcome(
            case_id="a",
            repeat=2,
            status="completed",
            score=60,
            passed=False,
            dimensions={"security": 50},
        ),
    ]
    summary = summarize(case("a"), outcomes)
    assert summary.score_mean == 70
    assert summary.score_std == 10
    assert summary.success_rate == 0.5
    assert summary.dimensions_mean == {"security": 75}
    table = render_summary([summary], repeats=2, threshold=70)
    assert "## Mean score per dimension" in table
    assert "| a | 75 |" in table


def test_corpus_for_benchmark_matches_requests_yaml() -> None:
    cases = build_corpus(load_requests(ROOT / "benchmarks" / "requests.yaml"), [])
    assert [c.id for c in cases][:1] == ["students-api"]
    assert len(cases) == 6
