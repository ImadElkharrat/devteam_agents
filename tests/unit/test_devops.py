"""Tests for the DevOps agent: static validation, feedback loop, real Docker (live)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from devteam.agents.base import AgentContext
from devteam.agents.developer import render_requirements
from devteam.agents.devops import (
    CI_WORKFLOW,
    REQUIRED_FILES,
    DevOpsAgent,
    DevOpsError,
    container_port,
    env_vars_used,
    validate_deployment_files,
)
from devteam.config import LLMConfig, LLMProvider
from devteam.llm.client import FakeLLM, LLMClient
from devteam.memory.store import MemoryStore
from devteam.memory.workspace import Workspace
from devteam.protocol.artifacts import DeploymentPackage, Design
from devteam.protocol.messages import AgentName
from devteam.tools import docker_build
from devteam.tools.docker_build import BuildResult, ProbeResult

if TYPE_CHECKING:
    from uuid import UUID

FIXTURES = Path(__file__).parent.parent / "fixtures" / "llm_recordings"


def _fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


APP: dict[str, str] = _fixture("developer_students_api.json")["files"]
RECORDED: dict = _fixture("devops_students_api.json")
OPS: dict[str, str] = {f["path"]: f["content"] for f in RECORDED["files"]}


def with_file(path: str, content: str) -> dict:
    return {"files": [{"path": p, "content": content if p == path else c} for p, c in OPS.items()]}


# ---------------------------------------------------------------------------
# Static validation
# ---------------------------------------------------------------------------


class TestValidation:
    def test_recorded_files_are_valid(self) -> None:
        assert validate_deployment_files(OPS, app_sources=APP) == []

    def test_helpers(self) -> None:
        assert env_vars_used(APP) == {"DATABASE_URL", "API_KEY"}
        assert container_port(OPS["Dockerfile"]) == 8000

    @pytest.mark.parametrize(
        ("path", "old", "new", "problem"),
        [
            ("Dockerfile", "FROM python:3.11-slim AS builder", "FROM scratch AS x", "3.11"),
            ("Dockerfile", "USER appuser", "USER root", "non-root USER"),
            ("Dockerfile", "EXPOSE 8000", "", "EXPOSE"),
            ("Dockerfile", '"--host", "0.0.0.0"', '"--host", "127.0.0.1"', "0.0.0.0"),  # noqa: S104
            ("Dockerfile", "app.main:app", "main:app", "CMD must start uvicorn"),
            (".env.example", "API_KEY=", "OTHER=", "API_KEY"),
            (".dockerignore", ".env\n", "", "exclude .env"),
            (CI_WORKFLOW, "bandit -r app", "echo skip", None),  # pip-audit still there
            (CI_WORKFLOW, "ruff", "lint-tool", "lint stage"),  # both install and run
            (CI_WORKFLOW, "docker build -t students-api .", "echo build", "docker build"),
            ("Makefile", "\tpytest --cov=app", "    pytest --cov=app", "TAB"),
            ("Makefile", "test:\n", "check:\n", "missing targets: test"),
            ("docker-compose.yml", "    build: .\n", "", "'build' and 'ports'"),
            ("docker-compose.yml", "services:", "services: [", "not valid YAML"),
            ("README.md", "/health", "/status", "README.md"),
        ],
    )
    def test_detects_problem(self, path: str, old: str, new: str, problem: str | None) -> None:
        assert old in OPS[path]
        files = {**OPS, path: OPS[path].replace(old, new)}
        problems = validate_deployment_files(files, app_sources=APP)
        if problem is None:
            assert problems == []
        else:
            assert any(problem in p for p in problems), problems

    def test_single_stage_rejected(self) -> None:
        single = (
            "FROM python:3.11-slim\nUSER app\nEXPOSE 8000\n" + OPS["Dockerfile"].splitlines()[-1]
        )
        problems = validate_deployment_files({**OPS, "Dockerfile": single}, app_sources=APP)
        assert any("multi-stage" in p for p in problems)

    def test_missing_files(self) -> None:
        files = {k: v for k, v in OPS.items() if k != "Makefile"}
        assert validate_deployment_files(files, app_sources=APP) == ["Missing files: Makefile"]


# ---------------------------------------------------------------------------
# Agent (Docker mocked)
# ---------------------------------------------------------------------------


@pytest.fixture
def setup(tmp_path: Path) -> tuple[MemoryStore, UUID, Path]:
    store = MemoryStore(tmp_path / "mem.db")
    run_id = store.create_run("Create a student management API")
    design = Design.model_validate(_fixture("architect_students_api.json"))
    store.put_artifact(run_id, design, AgentName.ARCHITECT)
    ws = Workspace(tmp_path / "workspaces", run_id)
    for path, content in APP.items():
        ws.write_file(path, content)
    ws.write_file("requirements.txt", render_requirements(design))
    ws.commit("developer: generate")
    return store, run_id, tmp_path / "workspaces"


class FakeDocker:
    """Replaces the docker_build functions; records calls."""

    def __init__(self, builds: list[bool], health: list[bool] | None = None) -> None:
        self.builds = list(builds)
        self.health = list(health or [True] * len(builds))
        self.calls: list[str] = []

    def install(self, monkeypatch: pytest.MonkeyPatch, *, available: bool = True) -> None:
        monkeypatch.setattr(docker_build, "check_docker", lambda: available)
        monkeypatch.setattr(docker_build, "build_image", self.build)
        monkeypatch.setattr(docker_build, "run_and_probe", self.probe)
        monkeypatch.setattr(
            docker_build, "remove_image", lambda tag: self.calls.append(f"rmi {tag}")
        )

    def build(self, context: Path, tag: str, **_: object) -> BuildResult:
        self.calls.append("build")
        assert (context / "Dockerfile").is_file()
        ok = self.builds.pop(0)
        return BuildResult(success=ok, log="ok" if ok else "ERROR: pip install failed")

    def probe(self, tag: str, *, container_port: int, **_: object) -> ProbeResult:
        self.calls.append(f"probe:{container_port}")
        ok = self.health.pop(0)
        return ProbeResult(started=True, health_ok=ok, status_code=200 if ok else 500, logs="log")


def make_agent(store: MemoryStore, ws_dir: Path, responses: list, retries: int = 2) -> DevOpsAgent:
    client = LLMClient(LLMConfig(provider=LLMProvider.FAKE, max_retries=retries))
    client.model = FakeLLM(responses=responses)
    return DevOpsAgent(client, store, ws_dir)


class TestAgent:
    def test_happy_path(self, setup: tuple, monkeypatch: pytest.MonkeyPatch) -> None:
        store, run_id, ws_dir = setup
        docker = FakeDocker(builds=[True])
        docker.install(monkeypatch)
        result = make_agent(store, ws_dir, [RECORDED]).run(AgentContext(run_id=run_id))

        package = result.artifact
        assert isinstance(package, DeploymentPackage)
        assert package.build_succeeded
        assert package.smoke_test_passed
        assert package.health_url == "/health"
        assert package.ci_workflow_path == CI_WORKFLOW
        assert sorted(package.files) == sorted(REQUIRED_FILES)
        assert docker.calls[:2] == ["build", "probe:8000"]
        assert docker.calls[-1].startswith("rmi devteam-")

        ws = Workspace(ws_dir, run_id)
        assert ws.read_file("Dockerfile") == OPS["Dockerfile"]
        assert ws.log()[-1].message == "devops: deployment files"
        assert store.latest(run_id, DeploymentPackage) == package

    def test_invalid_files_are_sent_back(
        self, setup: tuple, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        store, run_id, ws_dir = setup
        FakeDocker(builds=[True]).install(monkeypatch)
        bad = with_file("Dockerfile", OPS["Dockerfile"].replace("USER appuser", "USER root"))
        agent = make_agent(store, ws_dir, [bad, RECORDED])
        package = agent.run(AgentContext(run_id=run_id)).artifact
        assert isinstance(package, DeploymentPackage)
        assert package.smoke_test_passed
        assert agent.llm.model.call_count == 2  # type: ignore[attr-defined]

    def test_build_failure_then_fix(self, setup: tuple, monkeypatch: pytest.MonkeyPatch) -> None:
        store, run_id, ws_dir = setup
        docker = FakeDocker(builds=[False, True])
        docker.install(monkeypatch)
        agent = make_agent(store, ws_dir, [RECORDED, RECORDED])
        package = agent.run(AgentContext(run_id=run_id)).artifact
        assert isinstance(package, DeploymentPackage)
        assert package.build_succeeded
        assert docker.calls.count("build") == 2

    def test_runtime_failure_exhausts_retries(
        self,
        setup: tuple,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        store, run_id, ws_dir = setup
        docker = FakeDocker(builds=[True, True], health=[False, False])
        docker.install(monkeypatch)
        agent = make_agent(store, ws_dir, [RECORDED], retries=1)
        with pytest.raises(DevOpsError) as exc_info:
            agent.run(AgentContext(run_id=run_id))
        assert exc_info.value.stage == "runtime"
        assert "GET /health -> 500" in exc_info.value.log
        assert docker.calls[-1].startswith("rmi")  # image cleaned up even on failure
        assert store.latest(run_id, DeploymentPackage) is None

    def test_build_failure_exhausts_retries(
        self,
        setup: tuple,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        store, run_id, ws_dir = setup
        FakeDocker(builds=[False, False]).install(monkeypatch)
        with pytest.raises(DevOpsError, match="build failed") as exc_info:
            make_agent(store, ws_dir, [RECORDED], retries=1).run(AgentContext(run_id=run_id))
        assert "pip install failed" in exc_info.value.log

    def test_docker_unavailable(self, setup: tuple, monkeypatch: pytest.MonkeyPatch) -> None:
        store, run_id, ws_dir = setup
        docker = FakeDocker(builds=[])
        docker.install(monkeypatch, available=False)
        package = make_agent(store, ws_dir, [RECORDED]).run(AgentContext(run_id=run_id)).artifact
        assert isinstance(package, DeploymentPackage)
        assert not package.build_succeeded
        assert not package.smoke_test_passed
        assert "Docker not available" in package.build_log_excerpt
        assert docker.calls == []

    def test_unexpected_file_rejected(self, setup: tuple, monkeypatch: pytest.MonkeyPatch) -> None:
        store, run_id, ws_dir = setup
        FakeDocker(builds=[True]).install(monkeypatch)
        sneaky = {"files": [*RECORDED["files"], {"path": "app/main.py", "content": "x = 1\n"}]}
        make_agent(store, ws_dir, [sneaky, RECORDED]).run(AgentContext(run_id=run_id))
        assert Workspace(ws_dir, run_id).read_file("app/main.py") == APP["app/main.py"]

    def test_prompt_lists_env_vars(self, setup: tuple) -> None:
        store, run_id, ws_dir = setup
        prompt = make_agent(store, ws_dir, [])._build_user_prompt(AgentContext(run_id=run_id))
        assert "API_KEY, DATABASE_URL" in prompt
        assert "`app.main:app`" in prompt
        assert "fastapi==0.115.0" in prompt

    def test_requires_code(self, tmp_path: Path) -> None:
        store = MemoryStore(tmp_path / "m.db")
        run_id = store.create_run("x")
        with pytest.raises(ValueError, match="No code to deploy"):
            make_agent(store, tmp_path / "w", []).run(AgentContext(run_id=run_id))


# ---------------------------------------------------------------------------
# Acceptance: real docker build + GET /health (needs Docker and network)
# ---------------------------------------------------------------------------


@pytest.mark.live
def test_real_docker_build_and_health(setup: tuple) -> None:
    if not docker_build.check_docker():
        pytest.skip("Docker daemon not available")
    store, run_id, ws_dir = setup
    package = make_agent(store, ws_dir, [RECORDED]).run(AgentContext(run_id=run_id)).artifact
    assert isinstance(package, DeploymentPackage)
    assert package.build_succeeded, package.build_log_excerpt
    assert package.smoke_test_passed, package.build_log_excerpt
