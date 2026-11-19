"""Benchmark runner (plan §9 Phase 7, §10.6): N cases x R repeats → comparison table.

For each case and repeat: run the full pipeline (orchestrator + six agents), evaluate
the run, write its report, then aggregate per case (mean ± std score, success rate,
loops, tokens, duration). Outputs in ``reports/benchmark-<timestamp>/``:
``results.json`` (every run), ``results.csv`` and ``summary.md`` (comparison table).

The pipeline is injected (``PipelineFn``) so the runner is tested without LLM or
Docker; :func:`make_pipeline` builds the real one from :class:`Settings`.
"""

from __future__ import annotations

import csv
import json
import logging
import statistics
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

from pydantic import BaseModel, Field

from devteam.evaluation.evaluator import Evaluator
from devteam.evaluation.report import write_report
from devteam.memory.store import RunStatus

if TYPE_CHECKING:
    from devteam.config import Settings
    from devteam.datasets.benchmark import BenchmarkCase
    from devteam.evaluation.judge import Judge
    from devteam.memory.store import MemoryStore

logger = logging.getLogger(__name__)


class PipelineResult(BaseModel):
    """What a pipeline run returns to the benchmark."""

    run_id: UUID
    status: str = RunStatus.COMPLETED.value
    loop_history: dict[str, int] = Field(default_factory=dict)
    tokens: dict[str, int] = Field(default_factory=dict, description="Tokens per agent")


PipelineFn = Callable[["BenchmarkCase"], PipelineResult]


class RunOutcome(BaseModel):
    case_id: str
    repeat: int
    run_id: str | None = None
    status: str
    score: float | None = None
    passed: bool = False
    dimensions: dict[str, float] = Field(default_factory=dict)
    judge_mean: float | None = None
    loops: int = 0
    tokens: int = 0
    duration_s: float = 0.0
    error: str | None = None
    report_dir: str | None = None

    @property
    def success(self) -> bool:
        """Pipeline completed and the evaluation passed the threshold."""
        return self.status == RunStatus.COMPLETED.value and self.passed


class CaseSummary(BaseModel):
    case_id: str
    name: str
    source: str
    runs: int
    success_rate: float
    score_mean: float | None
    score_std: float | None
    loops_mean: float
    tokens_mean: float
    duration_mean: float
    judge_mean: float | None
    dimensions_mean: dict[str, float] = Field(default_factory=dict)


def _mean(values: list[float]) -> float | None:
    return statistics.fmean(values) if values else None


def summarize(case: BenchmarkCase, outcomes: list[RunOutcome]) -> CaseSummary:
    scores = [o.score for o in outcomes if o.score is not None]
    judges = [o.judge_mean for o in outcomes if o.judge_mean is not None]
    dimension_names = sorted({name for o in outcomes for name in o.dimensions})
    return CaseSummary(
        case_id=case.id,
        name=case.name,
        source=case.source.value,
        runs=len(outcomes),
        success_rate=sum(o.success for o in outcomes) / len(outcomes) if outcomes else 0.0,
        score_mean=_mean(scores),
        score_std=statistics.pstdev(scores) if len(scores) > 1 else (0.0 if scores else None),
        loops_mean=statistics.fmean([o.loops for o in outcomes]) if outcomes else 0.0,
        tokens_mean=statistics.fmean([o.tokens for o in outcomes]) if outcomes else 0.0,
        duration_mean=statistics.fmean([o.duration_s for o in outcomes]) if outcomes else 0.0,
        judge_mean=_mean(judges),
        dimensions_mean={
            name: statistics.fmean(o.dimensions[name] for o in outcomes if name in o.dimensions)
            for name in dimension_names
        },
    )


def _fmt(value: float | None, digits: int = 1) -> str:
    return "—" if value is None else f"{value:.{digits}f}"


def render_summary(summaries: list[CaseSummary], *, repeats: int, threshold: float) -> str:
    header = (
        "| Case | Source | Runs | Success | Score (mean ± std) | Judge /5 | Loops | Tokens "
        "| Duration (s) |\n|---|---|---|---|---|---|---|---|---|"
    )
    rows = [
        f"| {s.case_id} | {s.source} | {s.runs} | {s.success_rate:.0%} | "
        f"{_fmt(s.score_mean)} ± {_fmt(s.score_std)} | {_fmt(s.judge_mean, 2)} | "
        f"{s.loops_mean:.1f} | {s.tokens_mean:.0f} | {s.duration_mean:.0f} |"
        for s in summaries
    ]
    all_runs = sum(s.runs for s in summaries)
    overall = sum(s.success_rate * s.runs for s in summaries) / all_runs if all_runs else 0.0
    scored = [s.score_mean for s in summaries if s.score_mean is not None]
    dimension_names = sorted({n for s in summaries for n in s.dimensions_mean})
    dim_table = ""
    if dimension_names:
        dim_table = (
            "\n\n## Mean score per dimension\n\n| Case | "
            + " | ".join(dimension_names)
            + " |\n|---|"
            + "---|" * len(dimension_names)
            + "\n"
            + "\n".join(
                f"| {s.case_id} | "
                + " | ".join(_fmt(s.dimensions_mean.get(n), 0) for n in dimension_names)
                + " |"
                for s in summaries
            )
        )
    return (
        "# Benchmark results\n\n"
        f"{len(summaries)} case(s) x {repeats} repeat(s) = {all_runs} run(s). "
        f"Success = pipeline completed **and** score ≥ {threshold:.0f}.\n\n"
        f"- Overall success rate: **{overall:.0%}**\n"
        f"- Mean score over cases: **{_fmt(_mean(scored))}**\n\n"
        f"{header}\n" + "\n".join(rows) + dim_table + "\n"
    )


class BenchmarkRunner:
    """Runs cases through a pipeline, evaluates each run and writes the results."""

    def __init__(  # noqa: PLR0913 - explicit dependencies keep the runner testable
        self,
        memory: MemoryStore,
        workspaces_dir: Path | str,
        reports_dir: Path | str,
        pipeline: PipelineFn,
        *,
        judge: Judge | None = None,
        threshold: float = 70.0,
        generator_model: str | None = None,
    ) -> None:
        self.memory = memory
        self.reports_dir = Path(reports_dir)
        self.pipeline = pipeline
        self.evaluator = Evaluator(memory, workspaces_dir, judge=judge, threshold=threshold)
        self.judge = judge
        self.threshold = threshold
        self.generator_model = generator_model

    def run_once(self, case: BenchmarkCase, repeat: int) -> RunOutcome:
        started = time.monotonic()
        try:
            result = self.pipeline(case)
        except Exception as exc:  # one broken run must not stop the benchmark
            logger.exception("Pipeline crashed on %s #%d", case.id, repeat)
            return RunOutcome(
                case_id=case.id,
                repeat=repeat,
                status=RunStatus.FAILED.value,
                duration_s=round(time.monotonic() - started, 2),
                error=f"{type(exc).__name__}: {exc}"[:500],
            )
        duration = round(time.monotonic() - started, 2)
        tokens = sum(result.tokens.values())
        process: dict[str, float] = {
            "duration_s": duration,
            "tokens_total": float(tokens),
            **{f"tokens_{agent}": float(n) for agent, n in result.tokens.items()},
        }
        report = self.evaluator.evaluate(
            result.run_id,
            loop_history=result.loop_history,
            process_metrics=process,
        )
        verdict = self.evaluator.last_verdict
        report_dir = write_report(
            report,
            self.reports_dir,
            run_id=result.run_id,
            request=case.prompt[:300],
            verdict=verdict,
            judge_model=self.judge.model_name if self.judge else None,
            generator_model=self.generator_model,
        )
        return RunOutcome(
            case_id=case.id,
            repeat=repeat,
            run_id=str(result.run_id),
            status=result.status,
            score=report.total_score,
            passed=report.passed,
            dimensions={d.name: d.score for d in report.dimensions},
            judge_mean=verdict.mean if verdict else None,
            loops=sum(result.loop_history.values()),
            tokens=tokens,
            duration_s=duration,
            report_dir=str(report_dir),
        )

    def run(self, cases: list[BenchmarkCase], *, repeats: int = 3) -> Path:
        """Run every case ``repeats`` times; returns the output directory."""
        if repeats < 1:
            raise ValueError("repeats must be >= 1")
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        out_dir = self.reports_dir / f"benchmark-{stamp}"
        out_dir.mkdir(parents=True, exist_ok=True)

        outcomes: list[RunOutcome] = []
        summaries: list[CaseSummary] = []
        for case in cases:
            case_outcomes = []
            for repeat in range(1, repeats + 1):
                logger.info("Benchmark %s run %d/%d", case.id, repeat, repeats)
                case_outcomes.append(self.run_once(case, repeat))
            outcomes += case_outcomes
            summaries.append(summarize(case, case_outcomes))

        payload: dict[str, Any] = {
            "created_at": stamp,
            "repeats": repeats,
            "threshold": self.threshold,
            "summaries": [s.model_dump(mode="json") for s in summaries],
            "runs": [o.model_dump(mode="json") for o in outcomes],
        }
        (out_dir / "results.json").write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        with (out_dir / "results.csv").open("w", encoding="utf-8", newline="") as handle:
            fields = [
                "case_id", "repeat", "run_id", "status", "score", "passed", "judge_mean",
                "loops", "tokens", "duration_s", "error",
            ]  # fmt: skip
            writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            for outcome in outcomes:
                writer.writerow(outcome.model_dump(mode="json"))
        (out_dir / "summary.md").write_text(
            render_summary(summaries, repeats=repeats, threshold=self.threshold),
            encoding="utf-8",
            newline="\n",
        )
        return out_dir


# ---------------------------------------------------------------------------
# Real pipeline (orchestrator + six agents)
# ---------------------------------------------------------------------------


def make_pipeline(settings: Settings, memory: MemoryStore) -> PipelineFn:
    """Build the real pipeline: one LLM client per agent (tokens counted per agent)."""
    from devteam.agents import (  # noqa: PLC0415 - heavy imports only for real runs
        AnalystAgent,
        ArchitectAgent,
        DeveloperAgent,
        DevOpsAgent,
        SecurityAgent,
        TesterAgent,
    )
    from devteam.llm.client import LLMClient  # noqa: PLC0415
    from devteam.orchestrator import BudgetConfig, Orchestrator  # noqa: PLC0415
    from devteam.protocol.messages import AgentName  # noqa: PLC0415

    budget = BudgetConfig(
        max_edge_iterations=settings.budget.max_loops_per_edge,
        max_tokens=settings.budget.max_tokens_per_run,
        max_wall_time_seconds=float(settings.budget.max_wall_time_seconds),
    )

    def pipeline(case: BenchmarkCase) -> PipelineResult:
        ws_dir = settings.workspaces_dir
        clients = {name: LLMClient(settings.llm) for name in AgentName}
        agents = {
            AgentName.ANALYST: AnalystAgent(clients[AgentName.ANALYST], memory),
            AgentName.ARCHITECT: ArchitectAgent(clients[AgentName.ARCHITECT], memory),
            AgentName.DEVELOPER: DeveloperAgent(clients[AgentName.DEVELOPER], memory, ws_dir),
            AgentName.TESTER: TesterAgent(clients[AgentName.TESTER], memory, ws_dir),
            AgentName.SECURITY: SecurityAgent(clients[AgentName.SECURITY], memory, ws_dir),
            AgentName.DEVOPS: DevOpsAgent(clients[AgentName.DEVOPS], memory, ws_dir),
        }
        extra: dict[str, Any] = {}
        if case.reference_openapi:
            extra["reference_openapi"] = case.reference_openapi
        orchestrator = Orchestrator(agents, memory, budget_config=budget)
        state = orchestrator.run(case.prompt, extra=extra)
        return PipelineResult(
            run_id=UUID(str(state["run_id"])),
            status=str(state.get("status", RunStatus.COMPLETED.value)),
            loop_history=dict(state.get("iterations", {})),
            tokens={
                name.value: client.total_tokens_used
                for name, client in clients.items()
                if name in agents
            },
        )

    return pipeline
