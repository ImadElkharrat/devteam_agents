"""CLI entry point for the devteam multi-agent software development system (§1, §8, §9 Phase 8).

Commands:
- ``devteam run``: execute pipeline on natural language request or BaxBench scenario.
- ``devteam benchmark``: run benchmark suite over requests and BaxBench scenarios.
- ``devteam serve``: launch FastAPI REST API server.
- ``devteam dashboard``: launch Streamlit visual studio dashboard.
- ``devteam version``: display version information.
"""

from __future__ import annotations

import logging
import subprocess
import sys
from pathlib import Path
from typing import Any
from uuid import UUID

import typer
import uvicorn
from rich.box import ROUNDED
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from devteam import __version__
from devteam.config import LLMConfig, LLMProvider, Settings, load_settings
from devteam.datasets import build_corpus, load_requests, load_scenarios
from devteam.evaluation import BenchmarkRunner, Evaluator, Judge, make_pipeline
from devteam.evaluation.report import write_report
from devteam.llm.client import LLMClient
from devteam.memory.store import MemoryStore
from devteam.orchestrator import EventEmitter, EventType, OrchestratorEvent
from devteam.pipeline import run_pipeline

app = typer.Typer(
    name="devteam",
    help="Multi-agent software development system — from natural language to deployable projects.",
    no_args_is_help=True,
)
console = Console()


def _setup_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def _format_event(event: OrchestratorEvent) -> None:
    """Format and print an event to the Rich console with clear live demo visuals."""
    time_str = event.timestamp.strftime("%H:%M:%S")

    if event.event_type == EventType.RUN_STARTED:
        console.print(
            Panel(
                f"[bold green]Run started:[/bold green] {event.run_id}\n[dim]{event.message}[/dim]",
                title="🚀 Pipeline Initialized",
                border_style="green",
            ),
        )
    elif event.event_type == EventType.AGENT_STARTED:
        agent_name = event.agent.value.upper() if event.agent else "AGENT"
        msg = f"[dim]{time_str}[/dim] [bold blue]▶ [{agent_name}][/bold blue] {event.message}"
        console.print(msg)
    elif event.event_type == EventType.AGENT_FINISHED:
        agent_name = event.agent.value.upper() if event.agent else "AGENT"
        msg = f"[dim]{time_str}[/dim] [bold green]✔ [{agent_name}][/bold green] {event.message}"
        console.print(msg)
    elif event.event_type == EventType.FEEDBACK_SENT:
        # Backward edge feedback loop
        data = event.data
        # The orchestrator emits {"edge": "tester->developer", "iteration": n, "feedback": {...}}
        edge = str(data.get("edge", "unknown->unknown"))
        from_agent, _, to_agent = (part.upper() for part in edge.partition("->"))
        feedback = data.get("feedback") or {}
        reason = event.message.split(": ", 1)[-1] if ": " in event.message else event.message
        iteration = data.get("iteration")
        console.print(
            Panel(
                f"[bold red]↩ FEEDBACK LOOP TRIGGERED:[/bold red] {from_agent} ➔ {to_agent}"
                f"{f' (iteration {iteration})' if iteration else ''}\n"
                f"[yellow]Reason:[/yellow] {reason}\n"
                f"[yellow]What failed:[/yellow] {feedback.get('what_failed', 'N/A')}\n"
                f"[yellow]Expected change:[/yellow] {feedback.get('expected_change', 'N/A')}",
                title="🔄 Backward Edge Activated",
                border_style="red",
            ),
        )
    elif event.event_type == EventType.LOOP_EXHAUSTED:
        console.print(
            Panel(
                f"[bold yellow]⚠ Loop iterations exhausted on edge:[/bold yellow] "
                f"{event.message}\nEscalating to partial deliverables.",
                title="Escalation Safeguard",
                border_style="yellow",
            ),
        )
    elif event.event_type == EventType.BUDGET_EXCEEDED:
        console.print(
            Panel(
                f"[bold red]⚠ Budget limit exceeded:[/bold red] {event.message}",
                title="Budget Cap",
                border_style="red",
            ),
        )
    elif event.event_type == EventType.RUN_COMPLETED:
        console.print(f"[dim]{time_str}[/dim] [bold green]🎉 {event.message}[/bold green]")


def _override_settings(
    base: Settings,
    provider: str | None,
    model: str | None,
    api_key: str | None,
) -> Settings:
    if not (provider or model or api_key):
        return base
    active_provider = LLMProvider(provider) if provider else base.llm.provider
    active_model = model or base.llm.model
    active_key = api_key or base.llm.api_key
    new_llm = LLMConfig(
        provider=active_provider,
        model=active_model,
        api_key=active_key,
        temperature=base.llm.temperature,
        max_retries=base.llm.max_retries,
        request_timeout=base.llm.request_timeout,
    )
    return Settings(
        llm=new_llm,
        judge=base.judge,
        budget=base.budget,
        logging=base.logging,
        project_root=base.project_root,
        workspaces_dir=base.workspaces_dir,
        data_dir=base.data_dir,
    )


def _handle_evaluation(
    run_uuid: UUID,
    request_desc: str,
    iterations: dict[str, Any],
    memory: MemoryStore,
    settings: Settings,
    reports_dir: Path,
    threshold: float,
) -> None:
    console.print("\n[bold cyan]Running automated evaluation & quality gate...[/bold cyan]")
    try:
        judge = (
            Judge(LLMClient(settings.judge)) if settings.llm.provider != LLMProvider.FAKE else None
        )
        evaluator = Evaluator(
            memory=memory,
            workspaces_dir=settings.workspaces_dir,
            judge=judge,
            threshold=threshold,
        )
        eval_report = evaluator.evaluate(run_uuid, loop_history=iterations)
        report_dir = write_report(
            eval_report,
            reports_dir,
            run_id=run_uuid,
            request=request_desc[:300],
            verdict=evaluator.last_verdict,
        )

        eval_table = Table(
            title=f"Evaluation Score: {eval_report.total_score:.1f} / 100",
            box=ROUNDED,
        )
        eval_table.add_column("Dimension", style="cyan")
        eval_table.add_column("Score", style="yellow")
        eval_table.add_column("Weight", style="dim")

        for dim in eval_report.dimensions:
            eval_table.add_row(dim.name, f"{dim.score:.1f}", str(dim.weight))

        console.print(eval_table)
        verdict_style = "bold green" if eval_report.passed else "bold red"
        verdict_text = "PASS" if eval_report.passed else "FAIL"
        console.print(
            f"Overall Quality Gate: [{verdict_style}]{verdict_text}[/{verdict_style}] "
            f"(Threshold: {threshold:.0f})",
        )
        console.print(f"[dim]Full report written to: {report_dir / 'report.md'}[/dim]")
    except Exception as eval_exc:
        console.print(f"[yellow]Evaluation could not complete: {eval_exc}[/yellow]")


@app.command()
def run(
    request: str | None = typer.Argument(
        None,
        help="Natural language project request (e.g. 'Create a student management API')",
    ),
    baxbench_id: str | None = typer.Option(
        None,
        "--baxbench-id",
        "-b",
        help="BaxBench scenario task_id or scenario_id (e.g. 'ClickCount-Python-FastAPI')",
    ),
    human_review: bool = typer.Option(
        False,
        "--human-review",
        help="Pause for human approval after Analyst and Architect stages",
    ),
    provider: str | None = typer.Option(
        None,
        "--provider",
        "-p",
        help="LLM provider (openai/anthropic/google/fake)",
    ),
    model: str | None = typer.Option(
        None,
        "--model",
        "-m",
        help="LLM model name",
    ),
    api_key: str | None = typer.Option(
        None,
        "--api-key",
        help="LLM API key override",
    ),
    no_eval: bool = typer.Option(
        False,
        "--no-eval",
        help="Skip final quality evaluation",
    ),
    threshold: float = typer.Option(
        70.0,
        "--threshold",
        help="Evaluation pass threshold (0-100)",
    ),
    reports_dir: Path = typer.Option(
        Path("reports"),
        "--reports-dir",
        help="Directory to save evaluation reports",
    ),
    verbose: bool = typer.Option(
        False,
        "--verbose",
        "-v",
        help="Enable verbose logging",
    ),
) -> None:
    """Run the multi-agent pipeline on a project request or BaxBench scenario."""
    _setup_logging(verbose)

    if not request and not baxbench_id:
        console.print(
            "[bold red]Error:[/bold red] You must provide either a request or --baxbench-id.",
        )
        raise typer.Exit(code=1)

    settings = _override_settings(load_settings(), provider, model, api_key)

    title = f"devteam v{__version__} — Multi-Agent Software Development System"
    console.print(f"[bold green]{title}[/bold green]")
    if baxbench_id:
        console.print(f"[bold]BaxBench Scenario:[/bold] {baxbench_id}")
    if request:
        console.print(f"[bold]Request:[/bold] {request}")
    console.print(
        f"[dim]Provider: {settings.llm.provider.value} | Model: {settings.llm.model} | "
        f"Human review: {human_review}[/dim]\n",
    )

    events = EventEmitter()
    events.subscribe(_format_event)
    memory = MemoryStore(settings.workspaces_dir / "devteam.db")

    try:
        orch, final_state = run_pipeline(
            request=request,
            baxbench_id=baxbench_id,
            settings=settings,
            memory=memory,
            events=events,
            human_review=human_review,
        )
    except Exception as exc:
        console.print(f"\n[bold red]Pipeline failed:[/bold red] {exc}")
        if verbose:
            console.print_exception()
        raise typer.Exit(code=2) from None

    run_uuid = UUID(str(final_state["run_id"]))
    status_str = str(final_state.get("status", "unknown")).upper()
    console.print(f"\n[bold]Run {run_uuid} Status:[/bold] [bold green]{status_str}[/bold green]")

    # Check for human review pause
    next_node = final_state.get("next_node")
    if human_review and next_node not in (None, "__end__"):
        console.print(
            f"\n[bold yellow]Paused for human review before stage: {next_node}[/bold yellow]",
        )
        proceed = typer.confirm("Do you approve and wish to resume?", default=True)
        if proceed:
            config = {"configurable": {"thread_id": str(run_uuid)}}
            final_state = orch.graph.invoke(None, config=config)
            res_status = final_state.get("status")
            console.print(
                f"[bold green]Resumed run completed with status: {res_status}[/bold green]",
            )
        else:
            console.print("[yellow]Execution halted by user at review point.[/yellow]")
            raise typer.Exit(code=0)

    # Summary table
    table = Table(title="Generated Artifacts & Pipeline Results", box=ROUNDED)
    table.add_column("Artifact Kind", style="cyan")
    table.add_column("Version", style="magenta")
    table.add_column("Status", style="green")

    stored_artifacts = memory.list_artifacts(run_uuid)
    for art in stored_artifacts:
        table.add_row(art.ref.kind.value, str(art.ref), "Stored in Memory")
    console.print(table)

    # Optional Evaluation Gate
    if not no_eval and stored_artifacts:
        _handle_evaluation(
            run_uuid=run_uuid,
            request_desc=request or baxbench_id or "",
            iterations=final_state.get("iterations", {}),
            memory=memory,
            settings=settings,
            reports_dir=reports_dir,
            threshold=threshold,
        )


@app.command()
def benchmark(
    repeats: int = typer.Option(3, "--repeats", "-r", help="Number of repetitions"),
    cases: str | None = typer.Option(None, "--cases", "-c", help="Comma-separated case IDs"),
    baxbench: int = typer.Option(0, "--baxbench", "-b", help="Add first N BaxBench scenarios"),
    no_judge: bool = typer.Option(False, "--no-judge", help="Skip LLM-as-judge evaluation"),
    threshold: float = typer.Option(70.0, "--threshold", help="Evaluation threshold score"),
    reports_dir: Path = typer.Option(Path("reports"), "--reports-dir", help="Output directory"),
) -> None:
    """Run benchmark corpus over custom requests and BaxBench scenarios (§7, §9)."""
    settings = load_settings()
    root = settings.project_root

    requests_file = root / "benchmarks" / "requests.yaml"
    if not requests_file.exists():
        console.print(f"[bold red]Requests file not found:[/bold red] {requests_file}")
        raise typer.Exit(code=1)

    requests = load_requests(requests_file)
    scenarios = []
    if baxbench > 0:
        csv_path = settings.data_dir / "baxbench_fastapi_scenarios.csv"
        if not csv_path.exists():
            csv_path = root / "data" / "baxbench_fastapi_scenarios.csv"
        scenarios = load_scenarios(csv_path)[:baxbench]

    corpus = build_corpus(requests, scenarios)

    if cases:
        wanted = {c.strip() for c in cases.split(",")}
        corpus = [c for c in corpus if c.id in wanted]
        unknown = wanted - {c.id for c in corpus}
        if unknown:
            console.print(f"[bold red]Unknown case ids:[/bold red] {', '.join(sorted(unknown))}")
            raise typer.Exit(code=2)

    console.print(
        f"[bold green]Running benchmark:[/bold green] {len(corpus)} cases x {repeats} repeats",
    )

    memory = MemoryStore(settings.workspaces_dir / "devteam.db")
    judge = None if no_judge else Judge(LLMClient(settings.judge))

    runner = BenchmarkRunner(
        memory=memory,
        workspaces_dir=settings.workspaces_dir,
        reports_dir=reports_dir,
        pipeline=make_pipeline(settings, memory),
        judge=judge,
        threshold=threshold,
        generator_model=f"{settings.llm.provider.value}/{settings.llm.model}",
    )

    out_dir = runner.run(corpus, repeats=repeats)
    summary_path = out_dir / "summary.md"
    if summary_path.exists():
        console.print("\n" + summary_path.read_text(encoding="utf-8"))
    console.print(f"[bold green]Benchmark complete! Results saved in:[/bold green] {out_dir}")


@app.command()
def serve(
    host: str = typer.Option("127.0.0.1", "--host", "-h", help="Bind host address"),
    port: int = typer.Option(8000, "--port", "-p", help="Bind port number"),
    reload: bool = typer.Option(False, "--reload", help="Enable server auto-reload"),
) -> None:
    """Launch the FastAPI REST API server."""
    console.print(f"[bold green]Starting devteam REST server on http://{host}:{port}[/bold green]")
    uvicorn.run("devteam.server:app", host=host, port=port, reload=reload)


@app.command()
def dashboard(
    port: int = typer.Option(8501, "--port", "-p", help="Streamlit dashboard port"),
) -> None:
    """Launch the Streamlit visual studio dashboard."""
    dashboard_path = Path(__file__).parent / "dashboard.py"
    console.print(f"[bold green]Launching Streamlit dashboard on port {port}...[/bold green]")
    cmd = [
        sys.executable,
        "-m",
        "streamlit",
        "run",
        str(dashboard_path),
        "--server.port",
        str(port),
    ]
    try:
        subprocess.run(cmd, check=True)  # noqa: S603
    except FileNotFoundError:
        console.print("[bold red]Streamlit is not installed: pip install streamlit[/bold red]")
        raise typer.Exit(code=1) from None


@app.command()
def version() -> None:
    """Show the devteam version."""
    console.print(f"devteam v{__version__}")


if __name__ == "__main__":
    app()
