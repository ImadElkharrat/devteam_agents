"""Replay a complete run of the real pipeline with recorded LLM answers (no API key needed).

Everything is real except the LLM: the LangGraph orchestrator, the six agents, the
static checks, the Docker test sandbox, bandit/detect-secrets/pip-audit, the real
``docker build`` + ``GET /health`` smoke test and the evaluator. Each agent's LLM is
replaced by a FakeLLM that returns the answers recorded in tests/fixtures/llm_recordings/.

This demonstrates the system's mechanics; it says nothing about LLM quality — use
scripts/run_benchmark.py with a real model for that.

Usage (from the project root, Docker running):
    python scripts/replay_demo.py              # clean run
    python scripts/replay_demo.py --with-loop  # injected bug -> tester->developer loop
Outputs: the run in workspaces/devteam.db (visible in the dashboard),
reports/runs/<run_id>/evaluation_report.md and docs/report/img/cli_run.svg.
"""

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

from rich.console import Console

from devteam import cli
from devteam.agents.developer import DEFAULT_BATCH_SIZE, plan_batches
from devteam.config import LLMConfig, LLMProvider, load_settings
from devteam.evaluation import Evaluator, write_report
from devteam.llm.client import FakeLLM, LLMClient
from devteam.memory.store import MemoryStore
from devteam.orchestrator.events import EventEmitter
from devteam.pipeline import run_pipeline
from devteam.protocol.artifacts import Design
from devteam.protocol.messages import AgentName

ROOT = Path(__file__).resolve().parent.parent
RECORDINGS = ROOT / "tests" / "fixtures" / "llm_recordings"
REQUEST = "Create a student management API"

# --with-loop: the Developer's first answer returns 400 instead of 409 on a duplicate
# email (a real bug against FR-006); the recorded patch fixes it.
BUG = ("status_code=status.HTTP_409_CONFLICT", "status_code=status.HTTP_400_BAD_REQUEST")
FIX_PATCH = {
    "summary": "Return 409 Conflict on duplicate email (FR-006)",
    "patches": [
        {
            "path": "app/routers/students.py",
            "edits": [{"search": BUG[1], "replace": BUG[0]}],
        },
    ],
}
CLASSIFICATION = {
    "analyses": [
        {
            "test_name": f"tests/test_students.py::{name}",
            "classification": "code_bug",
            "reasoning": "FR-006 requires 409 Conflict; the API answers 400.",
        }
        for name in (
            "test_fr006_duplicate_email_returns_409",
            "test_fr006_update_to_existing_email_returns_409",
        )
    ],
}


def _load(name: str) -> Any:
    return json.loads((RECORDINGS / name).read_text(encoding="utf-8"))


def recorded_clients(*, with_loop: bool = False) -> dict[AgentName, LLMClient]:
    """One FakeLLM per agent, primed with that agent's recorded answers."""
    design = Design.model_validate(_load("architect_students_api.json"))
    developer_files = dict(_load("developer_students_api.json")["files"])
    tests = _load("tester_full_students_api.json")
    developer_answers: list[Any] = []
    tester_answers: list[Any] = [tests]
    if with_loop:
        developer_files["app/routers/students.py"] = developer_files[
            "app/routers/students.py"
        ].replace(*BUG)
        tester_answers = [tests, CLASSIFICATION, tests]  # generate, classify, regenerate
    developer_answers = [
        {"files": [{"path": p, "content": developer_files[p]} for p in batch]}
        for batch in plan_batches(design.file_manifest, DEFAULT_BATCH_SIZE)
    ]
    if with_loop:
        developer_answers.append(FIX_PATCH)
    answers: dict[AgentName, list[Any]] = {
        AgentName.ANALYST: [_load("analyst_students_api.json")],
        AgentName.ARCHITECT: [_load("architect_students_api.json")],
        AgentName.DEVELOPER: developer_answers,
        AgentName.TESTER: tester_answers,
        AgentName.SECURITY: [_load("security_students_api.json")],
        AgentName.DEVOPS: [_load("devops_students_api.json")],
    }
    clients: dict[AgentName, LLMClient] = {}
    for name in AgentName:
        client = LLMClient(LLMConfig(provider=LLMProvider.FAKE, model="recorded", max_retries=1))
        client.model = FakeLLM(responses=answers.get(name, []))
        clients[name] = client
    return clients


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--with-loop", action="store_true", help="inject a bug to show a loop")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    settings = load_settings()
    memory = MemoryStore(settings.workspaces_dir / "devteam.db")

    # Use the real CLI event formatter, recorded so it can be exported as an image.
    recorder = Console(record=True, width=110, force_terminal=True)
    cli.console = recorder
    events = EventEmitter()
    events.subscribe(cli._format_event)  # noqa: SLF001 - reuse the CLI's live display

    title = "with an injected bug" if args.with_loop else "recorded LLM answers"
    recorder.rule(f"[bold]devteam — replay of a full run ({title})")
    started = time.monotonic()
    _, state = run_pipeline(
        REQUEST,
        settings=settings,
        memory=memory,
        events=events,
        clients=recorded_clients(with_loop=args.with_loop),
    )
    duration = round(time.monotonic() - started, 1)
    run_id = state["run_id"]

    from uuid import UUID  # noqa: PLC0415

    report = Evaluator(memory, settings.workspaces_dir).evaluate(
        UUID(run_id),
        loop_history=dict(state.get("iterations", {})),
        process_metrics={"duration_s": duration},
    )
    out = write_report(report, ROOT / "reports", run_id=run_id, request=REQUEST)

    recorder.rule("[bold]Evaluation")
    for d in report.dimensions:
        recorder.print(f"  {d.name:<28} {d.score:6.1f}   [dim]{d.details}[/dim]")
    recorder.print(
        f"\n  [bold]Total {report.total_score:.1f} / 100[/bold] — status {state.get('status')} "
        f"— {duration:.0f}s — report: {out.relative_to(ROOT).as_posix()}",
    )

    img = ROOT / "docs" / "report" / "img"
    img.mkdir(parents=True, exist_ok=True)
    name = "cli_run_loop.svg" if args.with_loop else "cli_run.svg"
    recorder.save_svg(str(img / name), title="devteam run (replay)")
    print(f"\nRun {run_id}: {report.total_score:.1f}/100, status {state.get('status')}")
    return 0 if state.get("status") == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
