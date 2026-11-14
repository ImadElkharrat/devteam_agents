"""Tests for devteam.cli."""

from __future__ import annotations

from typer.testing import CliRunner

from devteam import __version__
from devteam.cli import app

runner = CliRunner()


def test_cli_version() -> None:
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert __version__ in result.stdout


def test_cli_help() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "Multi-agent software development system" in result.stdout
    assert "run" in result.stdout
    assert "version" in result.stdout


def test_cli_run_skeleton() -> None:
    result = runner.invoke(app, ["run", "Create a student API", "--verbose"])
    assert result.exit_code == 0
    assert "Create a student API" in result.stdout
    assert "Verbose logging enabled" in result.stdout
    assert "Pipeline not yet implemented" in result.stdout

