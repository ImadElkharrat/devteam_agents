"""Docker sandbox runner for safe execution of generated code (§4, Phase 4).

The sandbox provides:

* Network isolation (``--network=none``)
* CPU and memory limits (``--cpus``, ``--memory``)
* Execution timeout (Python-side ``subprocess.run`` timeout)
* Non-root user inside the container

It is used by the Tester agent to run pytest + coverage in an isolated
environment, and later by the DevOps agent for build verification.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from pathlib import Path

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SandboxConfig:
    """Resource limits for the Docker sandbox."""

    timeout_seconds: int = 300
    memory_mb: int = 512
    cpus: float = 1.0
    network: bool = False


DEFAULT_CONFIG = SandboxConfig()


# ---------------------------------------------------------------------------
# Result models
# ---------------------------------------------------------------------------


class SandboxResult(BaseModel):
    """Raw result from running a command in the sandbox container."""

    exit_code: int
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False


class TestCaseDetail(BaseModel):
    """One test case extracted from the pytest runner output."""

    __test__ = False  # not a pytest test class

    nodeid: str
    outcome: str  # passed | failed | skipped
    duration_seconds: float = 0.0
    longrepr: str | None = None


class PytestResult(BaseModel):
    """Parsed pytest execution results from a sandbox run."""

    exit_code: int = 0
    total: int = 0
    passed: int = 0
    failed: int = 0
    errors: int = 0
    skipped: int = 0
    coverage_percent: float = 0.0
    test_cases: list[TestCaseDetail] = Field(default_factory=list)
    raw_output: str = ""
    timed_out: bool = False


# ---------------------------------------------------------------------------
# Dockerfile template + runner script
# ---------------------------------------------------------------------------

DOCKERFILE_TEMPLATE = """\
FROM python:3.11-slim

# Non-root user for safety
RUN useradd --create-home --shell /bin/bash runner
WORKDIR /app

# Install project deps first (layer caching)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt 2>/dev/null || true

# Install test tooling
RUN pip install --no-cache-dir pytest pytest-cov httpx

# Copy the entire project
COPY . .

# Ensure the project root is on PYTHONPATH so ``from app.X import Y`` works
ENV PYTHONPATH=/app

# /app belongs to root: the non-root user must write coverage data elsewhere,
# otherwise pytest-cov crashes (SQLITE_CANTOPEN) and coverage reads as 0 %.
ENV COVERAGE_FILE=/tmp/.coverage

# Switch to non-root
USER runner
"""

# A small pytest runner that uses a custom plugin to collect structured test
# results and outputs them as JSON after the normal terminal output.
_PYTEST_RUNNER = '''\
"""Pytest runner injected into the sandbox container by devteam."""
import json
import os
import sys

os.chdir("/app")
sys.path.insert(0, "/app")

import pytest  # noqa: E402


class _ResultCollector:
    """Pytest plugin that collects per-test outcomes."""

    def __init__(self):
        self.results = []

    def pytest_runtest_logreport(self, report):
        if report.when == "call" or (report.when == "setup" and report.failed):
            self.results.append({
                "nodeid": report.nodeid,
                "outcome": report.outcome,
                "duration": getattr(report, "duration", 0.0),
                "longrepr": str(report.longrepr) if report.longrepr else None,
            })


collector = _ResultCollector()
args = [
    "--tb=short",
    "-q",
    "--override-ini=addopts=",
    "--rootdir=/app",
]

# Add coverage if pytest-cov is installed
try:
    import pytest_cov  # noqa: F401
    args.extend(["--cov=.", "--cov-report=term"])
except ImportError:
    pass

# Forward extra paths from CLI
args.extend(sys.argv[1:])

exit_code = pytest.main(args, plugins=[collector])

# Emit structured results after the normal output
print()
print("__DEVTEAM_RESULTS_JSON__")
print(json.dumps({"exit_code": int(exit_code), "tests": collector.results}))
'''

# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class DockerNotAvailableError(RuntimeError):
    """Raised when Docker is not installed or not running."""


class SandboxBuildError(RuntimeError):
    """Raised when the Docker image build fails."""


# ---------------------------------------------------------------------------
# Docker helpers
# ---------------------------------------------------------------------------


def check_docker() -> bool:
    """Return ``True`` if Docker is available and the daemon is responsive."""
    docker = shutil.which("docker")
    if docker is None:
        return False
    try:
        result = subprocess.run(  # noqa: S603
            [docker, "info"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return False
    else:
        return result.returncode == 0


def _docker_exe() -> str:
    docker = shutil.which("docker")
    if docker is None:
        raise DockerNotAvailableError("Docker executable not found on PATH")
    return docker


def _image_tag(workspace_root: Path) -> str:
    """Deterministic image tag derived from the workspace path."""
    h = hashlib.sha256(str(workspace_root.resolve()).encode()).hexdigest()[:12]
    return f"devteam-sandbox-{h}"


# ---------------------------------------------------------------------------
# Build / Run / Cleanup
# ---------------------------------------------------------------------------


def build_sandbox_image(workspace_root: Path, *, tag: str | None = None) -> str:
    """Build a Docker image from *workspace_root* for sandboxed execution.

    Writes a temporary ``Dockerfile.devteam-sandbox`` and a pytest runner
    script into the workspace, builds the image, then removes them.

    Returns:
        The image tag.

    Raises:
        DockerNotAvailableError: If Docker is not on ``PATH``.
        SandboxBuildError: If ``docker build`` fails.
    """
    docker = _docker_exe()
    tag = tag or _image_tag(workspace_root)

    dockerfile_path = workspace_root / "Dockerfile.devteam-sandbox"
    runner_path = workspace_root / "_devteam_runner.py"

    try:
        # Write temp files the Dockerfile / runner need
        dockerfile_path.write_text(DOCKERFILE_TEMPLATE, encoding="utf-8")
        runner_path.write_text(_PYTEST_RUNNER, encoding="utf-8")

        result = subprocess.run(  # noqa: S603
            [docker, "build", "-f", dockerfile_path.name, "-t", tag, "."],
            cwd=workspace_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
            check=False,
        )
        if result.returncode != 0:
            raise SandboxBuildError(
                f"Docker build failed (exit {result.returncode}):\n{result.stderr[-2000:]}"
            )

        logger.info("Built sandbox image %s from %s", tag, workspace_root)
        return tag
    finally:
        for path in (dockerfile_path, runner_path):
            if path.exists():
                path.unlink()


def run_in_sandbox(
    workspace_root: Path,
    command: list[str],
    config: SandboxConfig | None = None,
    *,
    tag: str | None = None,
) -> SandboxResult:
    """Run *command* inside the sandbox container.

    The image identified by *tag* (or derived from *workspace_root*) must
    already exist — call :func:`build_sandbox_image` first.
    """
    docker = _docker_exe()
    cfg = config or DEFAULT_CONFIG
    tag = tag or _image_tag(workspace_root)

    docker_args = [
        docker,
        "run",
        "--rm",
        "--cpus",
        str(cfg.cpus),
        "--memory",
        f"{cfg.memory_mb}m",
    ]
    if not cfg.network:
        docker_args += ["--network", "none"]
    docker_args += [tag, *command]

    try:
        result = subprocess.run(  # noqa: S603
            docker_args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=cfg.timeout_seconds,
            check=False,
        )
        return SandboxResult(
            exit_code=result.returncode,
            stdout=result.stdout,
            stderr=result.stderr,
        )
    except subprocess.TimeoutExpired as exc:
        stdout = (
            exc.stdout.decode("utf-8", errors="replace")
            if isinstance(exc.stdout, bytes)
            else str(exc.stdout or "")
        )
        stderr = (
            exc.stderr.decode("utf-8", errors="replace")
            if isinstance(exc.stderr, bytes)
            else str(exc.stderr or "")
        )
        return SandboxResult(exit_code=-1, stdout=stdout, stderr=stderr, timed_out=True)


def cleanup_sandbox_image(workspace_root: Path, *, tag: str | None = None) -> None:
    """Remove the sandbox Docker image (best-effort)."""
    try:
        docker = _docker_exe()
    except DockerNotAvailableError:
        return
    tag = tag or _image_tag(workspace_root)
    subprocess.run(  # noqa: S603
        [docker, "rmi", "-f", tag],
        capture_output=True,
        check=False,
        timeout=30,
    )
    logger.debug("Removed sandbox image %s", tag)


# ---------------------------------------------------------------------------
# Pytest output parser
# ---------------------------------------------------------------------------

_COVERAGE_TOTAL_RE = re.compile(r"^TOTAL\s+\d+\s+\d+\s+(\d+)%", re.MULTILINE)
_JSON_MARKER = "__DEVTEAM_RESULTS_JSON__"


def parse_pytest_output(output: str) -> PytestResult:
    """Parse structured JSON results and coverage from the runner output.

    The runner script emits a JSON payload after the ``__DEVTEAM_RESULTS_JSON__``
    marker.  Coverage percentage is extracted from the ``TOTAL ... XX%`` line
    printed by ``pytest-cov``.
    """
    result = PytestResult(raw_output=output)

    # --- extract JSON test results ----------------------------------------
    if _JSON_MARKER in output:
        json_part = output.split(_JSON_MARKER, 1)[1].strip()
        json_line = json_part.split("\n", 1)[0].strip()
        try:
            data = json.loads(json_line)
            result.exit_code = data.get("exit_code", 1)
            for tc in data.get("tests", []):
                result.test_cases.append(
                    TestCaseDetail(
                        nodeid=tc["nodeid"],
                        outcome=tc["outcome"],
                        duration_seconds=tc.get("duration", 0.0),
                        longrepr=tc.get("longrepr"),
                    ),
                )
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            logger.warning("Failed to parse pytest JSON: %s", exc)

    # --- counts -----------------------------------------------------------
    result.total = len(result.test_cases)
    result.passed = sum(1 for tc in result.test_cases if tc.outcome == "passed")
    result.failed = sum(1 for tc in result.test_cases if tc.outcome == "failed")
    result.skipped = sum(1 for tc in result.test_cases if tc.outcome == "skipped")
    # pytest reports both errors and failures with outcome="failed" via the
    # logreport plugin; separate "error" only appears for setup/collection
    # errors which the collector also captures as "failed".
    result.errors = 0

    # --- fallback: parse summary line if no structured results ------------
    if not result.test_cases:
        summary = re.search(
            r"(\d+) passed(?:.*?(\d+) failed)?(?:.*?(\d+) error)?(?:.*?(\d+) skipped)?",
            output,
        )
        if summary:
            result.passed = int(summary.group(1) or 0)
            result.failed = int(summary.group(2) or 0)
            result.errors = int(summary.group(3) or 0)
            result.skipped = int(summary.group(4) or 0)
            result.total = result.passed + result.failed + result.errors + result.skipped

    # --- coverage ---------------------------------------------------------
    cov_match = _COVERAGE_TOTAL_RE.search(output)
    if cov_match:
        result.coverage_percent = float(cov_match.group(1))

    return result


# ---------------------------------------------------------------------------
# High-level: build + run pytest + parse
# ---------------------------------------------------------------------------


def run_tests_in_sandbox(
    workspace_root: Path,
    config: SandboxConfig | None = None,
    *,
    test_paths: list[str] | None = None,
) -> PytestResult:
    """Build the sandbox image, execute pytest, parse and return results.

    This is the main entry point for the Tester agent.
    """
    cfg = config or DEFAULT_CONFIG

    tag = build_sandbox_image(workspace_root)
    try:
        command = ["python", "/app/_devteam_runner.py"]
        if test_paths:
            command.extend(test_paths)

        sandbox_result = run_in_sandbox(workspace_root, command, cfg, tag=tag)

        if sandbox_result.timed_out:
            return PytestResult(
                exit_code=-1,
                raw_output=sandbox_result.stdout + sandbox_result.stderr,
                timed_out=True,
            )

        full_output = sandbox_result.stdout
        if sandbox_result.stderr:
            full_output += "\n" + sandbox_result.stderr

        parsed = parse_pytest_output(full_output)
        parsed.exit_code = sandbox_result.exit_code if not parsed.test_cases else parsed.exit_code
        return parsed
    finally:
        cleanup_sandbox_image(workspace_root, tag=tag)
