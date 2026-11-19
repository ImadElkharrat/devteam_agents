"""Tests for devteam.cli (Phase 8 CLI interface)."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

from typer.testing import CliRunner

from devteam import __version__
from devteam.cli import app
from devteam.protocol.messages import AgentName

if TYPE_CHECKING:
    import pytest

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
    assert "benchmark" in result.stdout
    assert "serve" in result.stdout
    assert "dashboard" in result.stdout
    assert "version" in result.stdout


def test_cli_run_missing_both_request_and_baxbench_id() -> None:
    result = runner.invoke(app, ["run"])
    assert result.exit_code == 1
    assert "Error: You must provide either a request or --baxbench-id" in result.stdout


def test_cli_run_with_custom_request(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_run_pipeline = MagicMock()
    mock_orch = MagicMock()
    fake_state = {
        "run_id": "00000000-0000-0000-0000-000000000001",
        "status": "completed",
        "iterations": {},
    }
    mock_run_pipeline.return_value = (mock_orch, fake_state)

    monkeypatch.setattr("devteam.cli.run_pipeline", mock_run_pipeline)

    result = runner.invoke(app, ["run", "Create a student management API", "--no-eval"])
    assert result.exit_code == 0
    assert "Run 00000000-0000-0000-0000-000000000001 Status:" in result.stdout
    assert mock_run_pipeline.called
    kwargs = mock_run_pipeline.call_args[1]
    assert kwargs["request"] == "Create a student management API"


def test_cli_run_with_baxbench_id(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_run_pipeline = MagicMock()
    mock_orch = MagicMock()
    fake_state = {
        "run_id": "00000000-0000-0000-0000-000000000002",
        "status": "completed",
        "iterations": {},
    }
    mock_run_pipeline.return_value = (mock_orch, fake_state)
    monkeypatch.setattr("devteam.cli.run_pipeline", mock_run_pipeline)

    result = runner.invoke(app, ["run", "--baxbench-id", "ClickCount-Python-FastAPI", "--no-eval"])
    assert result.exit_code == 0
    assert "BaxBench Scenario: ClickCount-Python-FastAPI" in result.stdout
    assert mock_run_pipeline.called
    kwargs = mock_run_pipeline.call_args[1]
    assert kwargs["baxbench_id"] == "ClickCount-Python-FastAPI"


def test_cli_run_human_review_approval(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_run_pipeline = MagicMock()
    mock_orch = MagicMock()
    mock_orch.graph.invoke.return_value = {
        "run_id": "00000000-0000-0000-0000-000000000003",
        "status": "completed",
    }
    paused_state = {
        "run_id": "00000000-0000-0000-0000-000000000003",
        "status": "running",
        "next_node": AgentName.DEVELOPER.value,
        "iterations": {},
    }
    mock_run_pipeline.return_value = (mock_orch, paused_state)
    monkeypatch.setattr("devteam.cli.run_pipeline", mock_run_pipeline)

    # Input 'y' to approve resuming
    result = runner.invoke(app, ["run", "Student API", "--human-review", "--no-eval"], input="y\n")
    assert result.exit_code == 0
    assert "Paused for human review" in result.stdout
    assert "Resumed run completed with status: completed" in result.stdout
    assert mock_orch.graph.invoke.called


def test_cli_run_human_review_rejection(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_run_pipeline = MagicMock()
    mock_orch = MagicMock()
    paused_state = {
        "run_id": "00000000-0000-0000-0000-000000000004",
        "status": "running",
        "next_node": AgentName.ARCHITECT.value,
        "iterations": {},
    }
    mock_run_pipeline.return_value = (mock_orch, paused_state)
    monkeypatch.setattr("devteam.cli.run_pipeline", mock_run_pipeline)

    # Input 'n' to reject resuming
    result = runner.invoke(app, ["run", "Student API", "--human-review", "--no-eval"], input="n\n")
    assert result.exit_code == 0
    assert "Execution halted by user at review point" in result.stdout
    assert not mock_orch.graph.invoke.called


def test_cli_serve_invocation(monkeypatch: pytest.MonkeyPatch) -> None:
    with patch("uvicorn.run") as mock_uvicorn:
        result = runner.invoke(app, ["serve", "--port", "9000"])
        assert result.exit_code == 0
        assert "Starting devteam REST server on http://127.0.0.1:9000" in result.stdout
        mock_uvicorn.assert_called_once_with(
            "devteam.server:app",
            host="127.0.0.1",
            port=9000,
            reload=False,
        )


def test_cli_dashboard_invocation(monkeypatch: pytest.MonkeyPatch) -> None:
    with patch("subprocess.run") as mock_subprocess:
        result = runner.invoke(app, ["dashboard", "--port", "8600"])
        assert result.exit_code == 0
        assert "Launching Streamlit dashboard on port 8600" in result.stdout
        assert mock_subprocess.called
