"""CLI entry point for the devteam multi-agent system."""

from __future__ import annotations

import typer
from rich.console import Console

from devteam import __version__

app = typer.Typer(
    name="devteam",
    help=(
        "Multi-agent software development system. Generate complete projects from natural language."
    ),
    no_args_is_help=True,
)
console = Console()


@app.command()
def run(
    request: str = typer.Argument(..., help="Natural language project request"),
    human_review: bool = typer.Option(
        False,
        "--human-review",
        help="Pause for human approval after Analyst and Architect",
    ),
    provider: str = typer.Option(
        "openai",
        "--provider",
        "-p",
        help="LLM provider (openai/anthropic/google/fake)",
    ),
    model: str = typer.Option(
        "gpt-4o-mini",
        "--model",
        "-m",
        help="LLM model name",
    ),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Enable verbose logging"),
) -> None:
    """Run the multi-agent pipeline on a project request."""
    console.print(f"[bold green]devteam v{__version__}[/bold green]")
    console.print(f"[bold]Request:[/bold] {request}")
    options_summary = f"Provider: {provider} | Model: {model} | Human review: {human_review}"
    console.print(f"[dim]{options_summary}[/dim]")
    if verbose:
        console.print("[dim]Verbose logging enabled[/dim]")
    console.print("[yellow]⚠ Pipeline not yet implemented (Phase 6+). This is a skeleton.[/yellow]")


@app.command()
def version() -> None:
    """Show the version."""
    console.print(f"devteam v{__version__}")


if __name__ == "__main__":
    app()
