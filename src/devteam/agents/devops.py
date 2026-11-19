"""DevOps agent: makes the generated project deployable (§4.6).

1. The LLM writes the deployment files (multi-stage non-root ``Dockerfile``,
   ``.dockerignore``, ``docker-compose.yml``, ``.env.example``, GitHub Actions CI,
   ``Makefile``, ``README.md``).
2. :func:`validate_deployment_files` checks them statically (multi-stage, non-root,
   Python 3.11, ``EXPOSE``, uvicorn on 0.0.0.0, CI stages lint → test → security →
   build, every environment variable read by the code listed in ``.env.example``...).
3. A **real** ``docker build`` runs, then the container is started and
   ``GET /health`` must answer 200.

Any failure is sent back to the LLM with the evidence (problems or build/runtime
log). If it still fails after ``max_retries``, :class:`DevOpsError` carries the
log so the orchestrator can route it to the Developer (§3.2).
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from devteam.agents.base import AgentContext, AgentResult, BaseAgent
from devteam.agents.developer import GeneratedFile
from devteam.memory.workspace import Workspace
from devteam.protocol.artifacts import Artifact, CodeBundle, DeploymentPackage, Design
from devteam.protocol.messages import AgentName, Decision, DecisionCategory
from devteam.tools import docker_build

if TYPE_CHECKING:
    from devteam.llm.client import LLMClient
    from devteam.memory.store import MemoryStore

logger = logging.getLogger(__name__)

CI_WORKFLOW = ".github/workflows/ci.yml"
REQUIRED_FILES = (
    "Dockerfile",
    ".dockerignore",
    "docker-compose.yml",
    ".env.example",
    CI_WORKFLOW,
    "Makefile",
    "README.md",
)
TARGET_PYTHON = "python:3.11"
HEALTH_PATH = "/health"

_ENV_VAR_RE = re.compile(
    r"""os\.(?:environ\.get|getenv)\(\s*["'](\w+)["']|os\.environ\[\s*["'](\w+)["']\s*\]""",
)
_EXPOSE_RE = re.compile(r"^\s*EXPOSE\s+(\d+)", re.MULTILINE | re.IGNORECASE)
_CI_STAGES: dict[str, tuple[str, ...]] = {
    "lint": ("ruff", "flake8"),
    "test": ("pytest",),
    "security scan": ("bandit", "pip-audit", "pip_audit"),
    "docker build": ("docker build", "docker/build-push-action"),
}


class DeploymentFiles(BaseModel):
    """LLM answer: the complete content of every deployment file."""

    model_config = ConfigDict(extra="forbid")

    files: list[GeneratedFile] = Field(min_length=1)


class DevOpsError(RuntimeError):
    """Deployment still failing after all attempts; ``log`` is the evidence."""

    def __init__(self, stage: Literal["validation", "build", "runtime"], log: str) -> None:
        super().__init__(f"DevOps {stage} failed:\n{log[-2000:]}")
        self.stage = stage
        self.log = log


# ---------------------------------------------------------------------------
# Static validation
# ---------------------------------------------------------------------------


def env_vars_used(sources: dict[str, str]) -> set[str]:
    """Environment variables the application reads (``os.environ`` / ``os.getenv``)."""
    found: set[str] = set()
    for text in sources.values():
        for match in _ENV_VAR_RE.finditer(text):
            found.add(match.group(1) or match.group(2))
    return found


def container_port(dockerfile: str) -> int | None:
    match = _EXPOSE_RE.search(dockerfile)
    return int(match.group(1)) if match else None


def _check_dockerfile(text: str, entrypoint: str) -> list[str]:
    problems: list[str] = []
    lines = [
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    froms = [line for line in lines if line.upper().startswith("FROM ")]
    if len(froms) < 2:  # noqa: PLR2004
        problems.append("Dockerfile must be multi-stage (at least two FROM instructions)")
    if froms and not all(TARGET_PYTHON in line for line in froms):
        problems.append(
            f"Every FROM must use a {TARGET_PYTHON} image (generated code targets 3.11)"
        )
    users = [
        line.split(maxsplit=1)[1].strip() for line in lines if line.upper().startswith("USER ")
    ]
    if not users or users[-1].split(":")[0] in {"root", "0"}:
        problems.append("The final stage must switch to a non-root USER")
    if container_port(text) is None:
        problems.append("Dockerfile must EXPOSE the application port")
    run_lines = [line for line in lines if line.upper().startswith(("CMD", "ENTRYPOINT"))]
    command = run_lines[-1] if run_lines else ""
    if "uvicorn" not in command or entrypoint not in command:
        problems.append(f"CMD must start uvicorn with {entrypoint}")
    if "0.0.0.0" not in command:  # noqa: S104 - checking the container binds publicly
        problems.append("uvicorn must listen on 0.0.0.0 inside the container")
    return problems


def _check_compose(text: str) -> list[str]:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        return [f"docker-compose.yml is not valid YAML: {exc}"]
    services = data.get("services") if isinstance(data, dict) else None
    if not isinstance(services, dict) or not services:
        return ["docker-compose.yml must define at least one service"]
    if not any(isinstance(s, dict) and "build" in s and "ports" in s for s in services.values()):
        return ["docker-compose.yml needs a service with 'build' and 'ports'"]
    return []


def check_ci_workflow(text: str) -> list[str]:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        return [f"{CI_WORKFLOW} is not valid YAML: {exc}"]
    if not isinstance(data, dict):
        return [f"{CI_WORKFLOW} must be a mapping"]
    problems: list[str] = []
    if "on" not in data and True not in data:  # YAML 1.1 parses the key `on` as True
        problems.append(f"{CI_WORKFLOW} has no trigger ('on')")
    jobs = data.get("jobs")
    if not isinstance(jobs, dict) or not jobs:
        return [*problems, f"{CI_WORKFLOW} has no jobs"]
    commands = " ".join(
        str(step.get("run", "")) + " " + str(step.get("uses", ""))
        for job in jobs.values()
        if isinstance(job, dict)
        for step in job.get("steps", []) or []
        if isinstance(step, dict)
    ).lower()
    for stage, keywords in _CI_STAGES.items():
        if not any(k in commands for k in keywords):
            problems.append(f"CI workflow is missing the {stage} stage ({' / '.join(keywords)})")
    return problems


def _check_makefile(text: str) -> list[str]:
    problems: list[str] = []
    in_recipe = False
    for number, line in enumerate(text.splitlines(), 1):
        if re.match(r"^[A-Za-z0-9_.-]+\s*:", line):
            in_recipe = True
        elif not line.strip():
            in_recipe = False
        elif in_recipe and line.startswith(" "):
            problems.append(f"Makefile line {number}: recipe lines must start with a TAB")
            break
    targets = set(re.findall(r"^([A-Za-z0-9_.-]+)\s*:", text, re.MULTILINE))
    missing = {"install", "test", "run"} - targets
    if missing:
        problems.append(f"Makefile is missing targets: {', '.join(sorted(missing))}")
    return problems


def validate_deployment_files(
    files: dict[str, str],
    *,
    app_sources: dict[str, str],
    entrypoint: str = "app.main:app",
) -> list[str]:
    """Static checks on the deployment files. Returns human-readable problems."""
    missing = [f for f in REQUIRED_FILES if f not in files]
    if missing:
        return [f"Missing files: {', '.join(missing)}"]
    problems = _check_dockerfile(files["Dockerfile"], entrypoint)
    problems += _check_compose(files["docker-compose.yml"])
    problems += check_ci_workflow(files[CI_WORKFLOW])
    problems += _check_makefile(files["Makefile"])

    declared = {
        line.split("=", 1)[0].strip()
        for line in files[".env.example"].splitlines()
        if "=" in line and not line.lstrip().startswith("#")
    }
    undeclared = sorted(env_vars_used(app_sources) - declared)
    if undeclared:
        problems.append(f".env.example must declare: {', '.join(undeclared)}")
    if ".env" not in files[".dockerignore"].split():
        problems.append(".dockerignore must exclude .env")
    readme = files["README.md"].lower()
    if "docker" not in readme or HEALTH_PATH not in readme:
        problems.append("README.md must explain how to run with Docker and mention /health")
    return problems


# ---------------------------------------------------------------------------
# Agent
# ---------------------------------------------------------------------------


class DevOpsAgent(BaseAgent):
    """Specialist that produces a verified :class:`DeploymentPackage`."""

    name: ClassVar[AgentName] = AgentName.DEVOPS
    output_schema: ClassVar[type[Artifact]] = DeploymentPackage

    def __init__(  # noqa: PLR0913 - verification knobs are keyword-only
        self,
        llm: LLMClient,
        memory: MemoryStore,
        workspaces_dir: Path | str,
        *,
        verify: bool = True,
        keep_image: bool = False,
        build_timeout: float = 1800,
    ) -> None:
        super().__init__(llm, memory)
        self.workspaces_dir = Path(workspaces_dir)
        self.verify = verify
        self.keep_image = keep_image
        self.build_timeout = build_timeout  # first build pulls images: can be slow

    # ---- prompt -------------------------------------------------------------

    def _app_sources(self, ws: Workspace) -> dict[str, str]:
        return {
            p: ws.read_file(p)
            for p in ws.list_files()
            if p.endswith(".py") and not p.startswith("tests/")
        }

    def _build_user_prompt(self, ctx: AgentContext) -> str:
        ws = Workspace(self.workspaces_dir, ctx.run_id)
        design = self.memory.latest(ctx.run_id, Design)
        bundle = self.memory.latest(ctx.run_id, CodeBundle)
        entrypoint = bundle.entrypoint if bundle else "app.main:app"
        env_vars = sorted(env_vars_used(self._app_sources(ws)))
        parts = [
            f"## ASGI entrypoint\n`{entrypoint}`",
            f"## Environment variables read by the code\n{', '.join(env_vars) or '(none)'}",
            "## requirements.txt\n```\n"
            + (ws.read_file("requirements.txt") if ws.exists("requirements.txt") else "")
            + "```",
            "## Project files\n" + "\n".join(f"- {p}" for p in ws.list_files()),
        ]
        if design is not None:
            parts.append(
                "## API contract\n"
                + "\n".join(f"- {e.method} {e.path}" for e in design.api_contract),
            )
        if ctx.feedback:
            parts.append(f"## Feedback\n{ctx.feedback}")
        parts.append(
            "## Write exactly these files\n" + "\n".join(f"- `{f}`" for f in REQUIRED_FILES)
        )
        return "\n\n".join(parts)

    # ---- verification -----------------------------------------------------------

    def _verify_in_docker(
        self,
        ws: Workspace,
        tag: str,
        port: int,
    ) -> tuple[str | None, str, bool]:
        """Return (failed stage or None, log excerpt, smoke ok)."""
        build = docker_build.build_image(ws.root, tag, timeout=self.build_timeout)
        if not build.success:
            return "build", build.log, False
        probe = docker_build.run_and_probe(
            tag,
            container_port=port,
            env_file=ws.resolve(".env.example"),
            health_path=HEALTH_PATH,
        )
        if not probe.health_ok:
            detail = f"GET {HEALTH_PATH} -> {probe.status_code}" if probe.started else "crashed"
            return "runtime", f"Container {detail}\n{probe.logs}", False
        return None, build.log[-1000:], True

    # ---- entry point --------------------------------------------------------------

    def run(self, ctx: AgentContext) -> AgentResult:
        ws = Workspace(self.workspaces_dir, ctx.run_id)
        app_sources = self._app_sources(ws)
        if not app_sources:
            raise ValueError(f"No code to deploy in workspace of run {ctx.run_id}")
        bundle = self.memory.latest(ctx.run_id, CodeBundle)
        entrypoint = bundle.entrypoint if bundle else "app.main:app"
        docker_ok = self.verify and docker_build.check_docker()
        tag = f"devteam-{str(ctx.run_id)[:12]}:latest"

        prompt = self._build_user_prompt(ctx)
        feedback = ""
        stage: Literal["validation", "build", "runtime"] = "validation"
        log = ""
        smoke_ok = False
        try:
            for attempt in range(self.llm.config.max_retries + 1):
                answer = self.llm.generate_structured(
                    prompt + feedback,
                    DeploymentFiles,
                    system=self._system_prompt,
                )
                files = {f.path.replace("\\", "/"): f.content for f in answer.files}
                extra = sorted(set(files) - set(REQUIRED_FILES))
                problems = [f"Unexpected files: {', '.join(extra)}"] if extra else []
                problems += validate_deployment_files(
                    files,
                    app_sources=app_sources,
                    entrypoint=entrypoint,
                )
                if problems:
                    stage, log = "validation", "\n".join(f"- {p}" for p in problems)
                    feedback = f"\n\n## CORRECTION NEEDED\nYour files are invalid:\n{log}"
                    continue
                for path, content in files.items():
                    ws.write_file(path, content)
                if not docker_ok:
                    log = "Docker not available: build and smoke test were not run."
                    break
                port = container_port(files["Dockerfile"]) or 8000
                failed, log, smoke_ok = self._verify_in_docker(ws, tag, port)
                if failed is None:
                    break
                stage = "build" if failed == "build" else "runtime"
                logger.warning("DevOps attempt %d: %s failed", attempt + 1, stage)
                feedback = (
                    f"\n\n## CORRECTION NEEDED\nThe {stage} failed. Log (tail):\n```\n"
                    f"{log[-3000:]}\n```"
                )
            else:
                raise DevOpsError(stage, log)
        finally:
            if docker_ok and not self.keep_image:
                docker_build.remove_image(tag)

        commit = ws.commit("devops: deployment files")
        package = DeploymentPackage(
            files=list(REQUIRED_FILES),
            image_tag=tag if docker_ok else None,
            build_succeeded=bool(docker_ok),
            build_log_excerpt=log[-2000:],
            smoke_test_passed=smoke_ok,
            health_url=HEALTH_PATH if smoke_ok else None,
            ci_workflow_path=CI_WORKFLOW,
        )
        ref = self.memory.put_artifact(ctx.run_id, package, self.name)
        summary = (
            "Deployment verified: docker build OK, GET /health 200"
            if smoke_ok
            else "Deployment files written; Docker unavailable, build not verified"
        )
        self.memory.log_decision(
            Decision(
                run_id=ctx.run_id,
                agent=self.name,
                category=DecisionCategory.OTHER,
                summary=summary,
                rationale=f"commit {commit}" if commit else "",
                artifact_refs=[str(ref)],
            ),
        )
        return AgentResult(artifact=package, artifact_ref=ref, decisions=[summary])
