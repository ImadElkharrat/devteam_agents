"""Evaluation report rendering: ``evaluation_report.md`` + ``evaluation_report.json`` (§8.4).

Reports are written under ``reports/runs/<run_id>/`` — never inside the generated
project's workspace, which must stay a clean deliverable.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from devteam.evaluation.judge import Criterion

if TYPE_CHECKING:
    from uuid import UUID

    from devteam.evaluation.judge import JudgeVerdict
    from devteam.protocol.artifacts import EvaluationReport


def _table(headers: list[str], rows: list[list[str]]) -> str:
    lines = [
        "| " + " | ".join(headers) + " |",
        "|" + "|".join("---" for _ in headers) + "|",
    ]
    lines += ["| " + " | ".join(cell.replace("|", "\\|") for cell in row) + " |" for row in rows]
    return "\n".join(lines)


def render_markdown(  # noqa: PLR0913 - every argument is a report section
    report: EvaluationReport,
    *,
    run_id: UUID | str,
    request: str = "",
    verdict: JudgeVerdict | None = None,
    judge_model: str | None = None,
    generator_model: str | None = None,
) -> str:
    status = "✅ PASSED" if report.passed else "❌ BELOW THRESHOLD"
    out: list[str] = [
        "# Evaluation report",
        "",
        f"- **Run:** `{run_id}`",
    ]
    if request:
        out.append(f"- **Request:** {request}")
    out += [
        (
            f"- **Score:** **{report.total_score:.1f} / 100** — {status} "
            f"(threshold {report.threshold:.0f})"
        ),
        "",
        report.summary,
        "",
        "## Score breakdown (hard metrics)",
        "",
        _table(
            ["Dimension", "Weight", "Score", "Weighted", "How it was measured"],
            [
                [
                    d.name,
                    f"{d.weight:.0f}",
                    f"{d.score:.0f}",
                    f"{d.score * d.weight / 100:.1f}",
                    d.details,
                ]
                for d in report.dimensions
            ],
        ),
        "",
        "## Traceability matrix",
        "",
    ]
    if report.traceability:
        out.append(
            _table(
                ["Requirement", "Covered", "Tests"],
                [
                    [
                        r.requirement_id,
                        "✅" if r.covered else "❌",
                        ", ".join(r.test_names) or "—",
                    ]
                    for r in report.traceability
                ],
            ),
        )
    else:
        out.append("_No specification or no tests: nothing to trace._")

    out += ["", "## Feedback loops", ""]
    if report.loop_history:
        out.append(
            _table(
                ["Edge", "Iterations"],
                [[edge, str(n)] for edge, n in sorted(report.loop_history.items())],
            ),
        )
    else:
        out.append("_No backward loop was needed._")

    out += [
        "",
        "## LLM judge (reported separately, not part of the score)",
        "",
    ]
    if verdict is not None:
        out.append(
            _table(
                ["Criterion", "Score /5", "Justification"],
                [[s.criterion.value, str(s.score), s.justification] for s in verdict.scores],
            ),
        )
        out += ["", f"Mean: **{verdict.mean:.2f} / 5**. {verdict.summary}"]
    elif report.judge_scores:
        out.append(
            _table(
                ["Criterion", "Score /5"],
                [[c, f"{s:.0f}"] for c, s in report.judge_scores.items()],
            ),
        )
    else:
        out.append("_Judge not run._")
    if judge_model:
        out += ["", f"Judge model: `{judge_model}`."]
        if generator_model and judge_model == generator_model:
            out.append(
                "⚠️ The judge is the same model as the generators: scores may suffer from "
                "self-preference bias. Set `JUDGE_MODEL` to another model.",
            )

    if report.process_metrics:
        out += [
            "",
            "## Process metrics",
            "",
            _table(
                ["Metric", "Value"],
                [[k, f"{v:g}"] for k, v in sorted(report.process_metrics.items())],
            ),
        ]
    return "\n".join(out) + "\n"


def report_payload(
    report: EvaluationReport,
    *,
    run_id: UUID | str,
    verdict: JudgeVerdict | None = None,
    judge_model: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"run_id": str(run_id), **report.model_dump(mode="json")}
    if verdict is not None:
        payload["judge"] = {
            "model": judge_model,
            "mean": verdict.mean,
            "summary": verdict.summary,
            "scores": [s.model_dump(mode="json") for s in verdict.scores],
            "criteria": [c.value for c in Criterion],
        }
    return payload


def write_report(  # noqa: PLR0913 - forwards the rendering options
    report: EvaluationReport,
    reports_dir: Path | str,
    *,
    run_id: UUID | str,
    request: str = "",
    verdict: JudgeVerdict | None = None,
    judge_model: str | None = None,
    generator_model: str | None = None,
) -> Path:
    """Write ``evaluation_report.md`` and ``.json``; returns the run's report directory."""
    target = Path(reports_dir) / "runs" / str(run_id)
    target.mkdir(parents=True, exist_ok=True)
    markdown = render_markdown(
        report,
        run_id=run_id,
        request=request,
        verdict=verdict,
        judge_model=judge_model,
        generator_model=generator_model,
    )
    (target / "evaluation_report.md").write_text(markdown, encoding="utf-8", newline="\n")
    payload = report_payload(report, run_id=run_id, verdict=verdict, judge_model=judge_model)
    (target / "evaluation_report.json").write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return target
