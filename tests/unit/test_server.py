"""Unit tests for devteam.server (FastAPI REST API endpoints, Phase 8)."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import MagicMock
from uuid import uuid4

from fastapi.testclient import TestClient

from devteam import __version__
from devteam.memory.store import MemoryStore, RunStatus
from devteam.protocol.artifacts import ArtifactKind, Specification
from devteam.protocol.messages import AgentName
from devteam.server import _ACTIVE_ORCHESTRATORS, app

if TYPE_CHECKING:
    from pathlib import Path

client = TestClient(app)


def test_health_endpoint() -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": __version__}


def test_submit_run_empty_payload() -> None:
    response = client.post("/runs", json={})
    assert response.status_code == 400
    assert "Either 'request' or 'baxbench_id' must be specified" in response.json()["detail"]


def test_submit_run_with_request(tmp_path: Path, monkeypatch) -> None:
    test_db = tmp_path / "test_api.db"
    store = MemoryStore(test_db)
    monkeypatch.setattr("devteam.server.get_memory_store", lambda *args, **kwargs: store)
    monkeypatch.setattr("devteam.server._execute_run", lambda *args, **kwargs: None)

    response = client.post(
        "/runs",
        json={"request": "Create a student management API"},
    )
    assert response.status_code == 201
    data = response.json()
    assert "run_id" in data
    assert data["status"] == RunStatus.RUNNING.value
    assert "Pipeline execution initiated" in data["message"]


def test_list_runs(tmp_path: Path, monkeypatch) -> None:
    test_db = tmp_path / "test_api.db"
    store = MemoryStore(test_db)
    run1 = store.create_run("Request 1")
    run2 = store.create_run("Request 2")
    monkeypatch.setattr("devteam.server.get_memory_store", lambda *args, **kwargs: store)

    response = client.get("/runs")
    assert response.status_code == 200
    items = response.json()
    assert len(items) >= 2
    ids = [i["run_id"] for i in items]
    assert str(run1) in ids
    assert str(run2) in ids


def test_get_run_detail(tmp_path: Path, monkeypatch) -> None:
    test_db = tmp_path / "test_api.db"
    store = MemoryStore(test_db)
    run_id = store.create_run("Student API")
    monkeypatch.setattr("devteam.server.get_memory_store", lambda *args, **kwargs: store)

    response = client.get(f"/runs/{run_id}")
    assert response.status_code == 200
    data = response.json()
    assert data["run_id"] == str(run_id)
    assert data["request"] == "Student API"
    assert data["status"] == RunStatus.RUNNING.value


def test_get_run_not_found(tmp_path: Path, monkeypatch) -> None:
    test_db = tmp_path / "test_api.db"
    store = MemoryStore(test_db)
    monkeypatch.setattr("devteam.server.get_memory_store", lambda *args, **kwargs: store)

    unknown_id = uuid4()
    response = client.get(f"/runs/{unknown_id}")
    assert response.status_code == 404
    assert f"Run {unknown_id} not found" in response.json()["detail"]


def test_get_run_invalid_uuid() -> None:
    response = client.get("/runs/not-a-uuid")
    assert response.status_code == 400
    assert "Invalid UUID" in response.json()["detail"]


def test_get_run_artifacts(tmp_path: Path, monkeypatch) -> None:
    test_db = tmp_path / "test_api.db"
    store = MemoryStore(test_db)
    run_id = store.create_run("Spec Test Run")

    spec = Specification(
        title="Student API",
        summary="API for student management",
        functional_requirements=[
            {
                "id": "FR-001",
                "title": "Create student",
                "description": "Add new student record",
                "priority": "must",
                "acceptance_criteria": [
                    {"given": "valid payload", "when": "POST /students", "then": "201 Created"},
                ],
            },
        ],
    )
    store.put_artifact(run_id, spec, AgentName.ANALYST)
    monkeypatch.setattr("devteam.server.get_memory_store", lambda *args, **kwargs: store)

    # 1. List artifacts
    list_resp = client.get(f"/runs/{run_id}/artifacts")
    assert list_resp.status_code == 200
    arts = list_resp.json()
    assert len(arts) == 1
    assert arts[0]["kind"] == ArtifactKind.SPECIFICATION.value

    # 2. Get specific artifact kind
    get_resp = client.get(f"/runs/{run_id}/artifacts/specification")
    assert get_resp.status_code == 200
    content = get_resp.json()
    assert content["ref"] == "specification@v1"
    assert content["content"]["title"] == "Student API"

    # 3. Non-existent kind
    missing_resp = client.get(f"/runs/{run_id}/artifacts/design")
    assert missing_resp.status_code == 404


def test_get_run_events(tmp_path: Path, monkeypatch) -> None:
    test_db = tmp_path / "test_api.db"
    store = MemoryStore(test_db)
    run_id = store.create_run("Events Test Run")
    monkeypatch.setattr("devteam.server.get_memory_store", lambda *args, **kwargs: store)

    response = client.get(f"/runs/{run_id}/events")
    assert response.status_code == 200
    assert isinstance(response.json(), list)


def test_approve_run_resume() -> None:
    fake_run_id = str(uuid4())
    mock_orch = MagicMock()
    mock_orch.graph.invoke.return_value = {
        "status": "completed",
        "next_node": None,
    }
    _ACTIVE_ORCHESTRATORS[fake_run_id] = mock_orch

    try:
        response = client.post(f"/runs/{fake_run_id}/approve")
        assert response.status_code == 200
        data = response.json()
        assert data["run_id"] == fake_run_id
        assert data["status"] == "completed"
        assert mock_orch.graph.invoke.called
    finally:
        _ACTIVE_ORCHESTRATORS.pop(fake_run_id, None)


def test_approve_run_not_found() -> None:
    unknown_id = str(uuid4())
    response = client.post(f"/runs/{unknown_id}/approve")
    assert response.status_code == 404
