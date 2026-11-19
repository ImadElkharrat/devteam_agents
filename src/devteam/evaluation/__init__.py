"""Quality evaluation: hard metrics, LLM judge, reports and benchmark runner (§8)."""

from devteam.evaluation.benchmark import (
    BenchmarkRunner,
    CaseSummary,
    PipelineResult,
    RunOutcome,
    make_pipeline,
    render_summary,
    summarize,
)
from devteam.evaluation.evaluator import (
    DIMENSION_OWNERS,
    Evaluator,
    loop_history_from_memory,
    recommend_route,
)
from devteam.evaluation.judge import Criterion, Judge, JudgeVerdict
from devteam.evaluation.metrics import WEIGHTS
from devteam.evaluation.report import render_markdown, write_report

__all__ = [
    "DIMENSION_OWNERS",
    "WEIGHTS",
    "BenchmarkRunner",
    "CaseSummary",
    "Criterion",
    "Evaluator",
    "Judge",
    "JudgeVerdict",
    "PipelineResult",
    "RunOutcome",
    "loop_history_from_memory",
    "make_pipeline",
    "recommend_route",
    "render_markdown",
    "render_summary",
    "summarize",
    "write_report",
]
