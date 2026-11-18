"""Install and start a generated project locally (Phase 3 acceptance check).

Steps: create a throwaway virtualenv → ``pip install -r requirements.txt`` →
import the ASGI app → start uvicorn → ``GET /health`` must answer 200.

This needs network access for ``pip`` and runs the generated code on the host,
so it is only used for verification (live tests, manual check), never during
generation. Phase 4 moves execution into a Docker sandbox.
"""

import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
from pydantic import BaseModel

from devteam.memory.workspace import Workspace

HEALTH_PATH = "/health"


class SmokeResult(BaseModel):
    installed: bool = False
    imported: bool = False
    started: bool = False
    health_ok: bool = False
    log: str = ""

    @property
    def ok(self) -> bool:
        return self.installed and self.imported and self.started and self.health_ok


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _venv_python(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def _run(args: list[str], cwd: Path, timeout: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        args,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def smoke_test(
    ws: Workspace,
    *,
    python: str | None = None,
    entrypoint: str = "app.main:app",
    install_timeout: float = 600,
    start_timeout: float = 60,
) -> SmokeResult:
    """Install the project in a fresh venv, start it and probe ``GET /health``."""
    result = SmokeResult()
    log: list[str] = []
    venv = Path(tempfile.mkdtemp(prefix="devteam-venv-"))
    try:
        base_python = python or sys.executable
        created = _run([base_python, "-m", "venv", str(venv)], ws.root, 120)
        if created.returncode != 0:
            result.log = f"venv creation failed:\n{created.stderr}"
            return result
        py = str(_venv_python(venv))

        install = _run(
            [
                py,
                "-m",
                "pip",
                "install",
                "-q",
                "--disable-pip-version-check",
                "-r",
                "requirements.txt",
            ],
            ws.root,
            install_timeout,
        )
        log.append(f"$ pip install -r requirements.txt\n{install.stdout}{install.stderr}")
        if install.returncode != 0:
            result.log = "\n".join(log)
            return result
        result.installed = True

        module, _, attr = entrypoint.partition(":")
        imported = _run([py, "-c", f"import {module} as m; getattr(m, {attr!r})"], ws.root, 60)
        log.append(f"$ import {entrypoint}\n{imported.stdout}{imported.stderr}")
        if imported.returncode != 0:
            result.log = "\n".join(log)
            return result
        result.imported = True

        port = _free_port()
        server = subprocess.Popen(  # noqa: S603
            [py, "-m", "uvicorn", entrypoint, "--host", "127.0.0.1", "--port", str(port)],
            cwd=ws.root,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        try:
            deadline = time.monotonic() + start_timeout
            while time.monotonic() < deadline:
                if server.poll() is not None:
                    break  # crashed
                try:
                    response = httpx.get(f"http://127.0.0.1:{port}{HEALTH_PATH}", timeout=2)
                except httpx.TransportError:
                    time.sleep(0.5)
                    continue
                result.started = True
                result.health_ok = response.status_code == 200  # noqa: PLR2004
                log.append(f"GET {HEALTH_PATH} -> {response.status_code} {response.text[:200]}")
                break
        finally:
            server.terminate()
            try:
                output, _ = server.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                output, _ = server.communicate()
            log.append(f"$ uvicorn {entrypoint}\n{output[-4000:]}")
        result.log = "\n".join(log)
        return result
    finally:
        shutil.rmtree(venv, ignore_errors=True)
