"""Evaluator: final quality gate of a run (plan §8).

Reads every artifact of the run from shared memory, computes the six weighted
dimensions (``metrics``), the traceability matrix and the loop history, optionally
asks the LLM judge, then stores an :class:`EvaluationReport` (``evaluation_report@vN``).

When the score is below the threshold, :func:`recommend_route` names the agent
owning the weakest dimension — the backward edge "Evaluator → owner" of §3.2.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from devteam.evaluation import metrics
from devteam.memory.workspace import Workspace
from devteam.protocol.artifacts import (
    DeploymentPackage,
    Design,
    EvaluationReport,
    SecurityReport,
    Specification,
    TestReport,
)
from devteam.protocol.messages import AgentName, Decision, DecisionCategory

if TYPE_CHECKING:
    from uuid import UUID

    from devteam.evaluation.judge import Judge, JudgeVerdict
    from devteam.memory.store import MemoryStore

logger = logging.getLogger(__name__)

DEFAULT_THRESHOLD = 70.0

# Who should rework a weak dimension (Evaluator backward edge, §3.2).
DIMENSION_OWNERS: dict[str, AgentName] = {
    metrics.REQUIREMENTS_COVERAGE: AgentName.TESTER,
    metrics.TEST_HEALTH: AgentName.DEVELOPER,
    metrics.CODE_QUALITY: AgentName.DEVELOPER,
    metrics.SECURITY: AgentName.DEVELOPER,
    metrics.DEPLOYABILITY: AgentName.DEVOPS,
    metrics.DOCUMENTATION: AgentName.DEVELOPER,
}

_LOOP_RE = re.compile(r"\((?P<edge>[a-z]+->[a-z]+) #(?P<n>\d+)\)")


def recommend_route(report: EvaluationReport) -> AgentName | None:
    """Agent to send the run back to, or ``None`` when the run passed."""
    if report.passed:
        return None
    return DIMENSION_OWNERS.get(report.weakest_dimension().name)


def loop_history_from_memory(memory: MemoryStore, run_id: UUID) -> dict[str, int]:
    """Loops per edge, rebuilt from the orchestrator's LOOP_TRIGGER decisions."""
    history: dict[str, int] = {}
    for decision in memory.get_decisions(run_id):
        if decision.category != DecisionCategory.LOOP_TRIGGER:
            continue
        match = _LOOP_RE.search(decision.summary)
        if match:
            edge = match["edge"]
            history[edge] = max(history.get(edge, 0), int(match["n"]))
    return history


class Evaluator:
    """Computes, stores and returns the :class:`EvaluationReport` of a run."""

    def __init__(
        self,
        memory: MemoryStore,
        workspaces_dir: Path | str,
        *,
        judge: Judge | None = None,
        threshold: float = DEFAULT_THRESHOLD,
    ) -> None:
        self.memory = memory
        self.workspaces_dir = Path(workspaces_dir)
        self.judge = judge
        self.threshold = threshold
        self.last_verdict: JudgeVerdict | None = None

    def evaluate(
        self,
        run_id: UUID,
        *,
        loop_history: dict[str, int] | None = None,
        process_metrics: dict[str, float] | None = None,
    ) -> EvaluationReport:
        ws = Workspace(self.workspaces_dir, run_id)
        spec = self.memory.latest(run_id, Specification)
        design = self.memory.latest(run_id, Design)
        tests = self.memory.latest(run_id, TestReport)
        security = self.memory.latest(run_id, SecurityReport)
        package = self.memory.latest(run_id, DeploymentPackage)

        rows = metrics.traceability_matrix(spec, tests) if spec else []
        dimensions = [
            metrics.score_requirements_coverage(rows),
            metrics.score_test_health(tests),
            metrics.score_code_quality(ws),
            metrics.score_security(security),
            metrics.score_deployability(ws, package),
            metrics.score_documentation(ws, design),
        ]

        judge_scores: dict[str, float] = {}
        self.last_verdict = None
        if self.judge is not None:
            try:
                self.last_verdict = self.judge.grade(spec, design, ws)
                judge_scores = self.last_verdict.as_dict()
            except Exception:  # judge is advisory: never fail the evaluation
                logger.exception("LLM judge failed; report produced without judge scores")

        history = (
            loop_history
            if loop_history is not None
            else loop_history_from_memory(self.memory, run_id)
        )
        process = dict(process_metrics or {})
        process.setdefault("total_loops", float(sum(history.values())))

        draft = EvaluationReport(
            dimensions=dimensions,
            judge_scores=judge_scores,
            traceability=rows,
            loop_history=history,
            process_metrics=process,
            threshold=self.threshold,
        )
        weakest = draft.weakest_dimension()
        summary = (
            f"Score {draft.total_score:.1f}/100 "
            f"({'passed' if draft.passed else 'below'} threshold {self.threshold:.0f}). "
            f"Weakest: {weakest.name} ({weakest.score:.0f}) - {weakest.details}."
        )
        report = draft.model_copy(update={"summary": summary})

        ref = self.memory.put_artifact(run_id, report, AgentName.EVALUATOR)
        route = recommend_route(report)
        self.memory.log_decision(
            Decision(
                run_id=run_id,
                agent=AgentName.EVALUATOR,
                category=DecisionCategory.OTHER,
                summary=summary,
                rationale=f"recommended rework by: {route.value}" if route else "",
                artifact_refs=[str(ref)],
            ),
        )
        logger.info("Evaluation stored %s: %s", ref, summary)
        return report


def describe(report: EvaluationReport) -> dict[str, Any]:
    """Compact dict for tables and logs."""
    return {
        "total_score": report.total_score,
        "passed": report.passed,
        **{d.name: d.score for d in report.dimensions},
    }
