"""Real ``docker build`` + container smoke test for the DevOps agent (§4.6).

The container runs with CPU/memory limits and its port published on 127.0.0.1
only. It is always removed afterwards; the image is removed unless kept.
"""

import contextlib
import shutil
import socket
import subprocess
import time
import uuid
from pathlib import Path

import httpx
from pydantic import BaseModel

from devteam.tools.sandbox import DockerNotAvailableError, check_docker

__all__ = [
    "BuildResult",
    "DockerNotAvailableError",
    "ProbeResult",
    "build_image",
    "check_docker",
    "remove_image",
    "run_and_probe",
]

LOG_TAIL = 4000


class BuildResult(BaseModel):
    success: bool
    log: str = ""


class ProbeResult(BaseModel):
    started: bool = False
    health_ok: bool = False
    status_code: int | None = None
    logs: str = ""


def _docker() -> str:
    exe = shutil.which("docker")
    if exe is None:
        raise DockerNotAvailableError("Docker executable not found on PATH")
    return exe


def _run(
    args: list[str], *, cwd: Path | None = None, timeout: float = 60
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [_docker(), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def build_image(
    context: Path,
    tag: str,
    *,
    dockerfile: str = "Dockerfile",
    timeout: float = 1800,
) -> BuildResult:
    """``docker build`` of the project; the log tail is kept as evidence."""
    try:
        result = _run(["build", "-f", dockerfile, "-t", tag, "."], cwd=context, timeout=timeout)
    except subprocess.TimeoutExpired:
        return BuildResult(success=False, log=f"docker build timed out after {timeout}s")
    log = (result.stdout + "\n" + result.stderr).strip()
    return BuildResult(success=result.returncode == 0, log=log[-LOG_TAIL:])


def run_and_probe(  # noqa: PLR0913 - explicit knobs for the smoke test
    tag: str,
    *,
    container_port: int,
    env_file: Path | None = None,
    health_path: str = "/health",
    timeout: float = 60,
    memory_mb: int = 512,
) -> ProbeResult:
    """Start the image, wait for ``GET health_path`` to answer 200, then remove it."""
    name = f"devteam-smoke-{uuid.uuid4().hex[:10]}"
    host_port = _free_port()
    args = [
        "run",
        "-d",
        "--name",
        name,
        "--memory",
        f"{memory_mb}m",
        "--cpus",
        "1",
        "-p",
        f"127.0.0.1:{host_port}:{container_port}",
    ]
    if env_file is not None and env_file.is_file():
        args += ["--env-file", str(env_file)]
    started = _run([*args, tag], timeout=60)
    if started.returncode != 0:
        return ProbeResult(logs=started.stderr.strip()[-LOG_TAIL:])

    result = ProbeResult(started=True)
    try:
        deadline = time.monotonic() + timeout
        url = f"http://127.0.0.1:{host_port}{health_path}"
        while time.monotonic() < deadline:
            state = _run(["inspect", "-f", "{{.State.Running}}", name], timeout=15)
            if state.stdout.strip() != "true":
                result.started = False  # container exited (crash at startup)
                break
            try:
                response = httpx.get(url, timeout=2)
            except httpx.TransportError:
                time.sleep(1)
                continue
            result.status_code = response.status_code
            result.health_ok = response.status_code == 200  # noqa: PLR2004
            break
    finally:
        logs = _run(["logs", name], timeout=15)
        result.logs = (logs.stdout + logs.stderr).strip()[-LOG_TAIL:]
        _run(["rm", "-f", name], timeout=30)
    return result


def remove_image(tag: str) -> None:
    """Best-effort image removal."""
    with contextlib.suppress(DockerNotAvailableError, subprocess.TimeoutExpired):
        _run(["rmi", "-f", tag], timeout=60)
