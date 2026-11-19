"""Unit tests for the Docker sandbox runner (``devteam.tools.sandbox``).

All Docker calls are mocked — these tests run without Docker installed.
"""

from __future__ import annotations

import json
import subprocess
import textwrap
from unittest.mock import MagicMock, patch

import pytest

from devteam.tools.sandbox import (
    DockerNotAvailableError,
    PytestResult,
    SandboxBuildError,
    SandboxConfig,
    SandboxResult,
    TestCaseDetail,
    _image_tag,
    build_sandbox_image,
    check_docker,
    cleanup_sandbox_image,
    parse_pytest_output,
    run_in_sandbox,
    run_tests_in_sandbox,
)

# ---------------------------------------------------------------------------
# Config & model tests
# ---------------------------------------------------------------------------


class TestSandboxConfig:
    def test_defaults(self):
        cfg = SandboxConfig()
        assert cfg.timeout_seconds == 300
        assert cfg.memory_mb == 512
        assert cfg.cpus == 1.0
        assert cfg.network is False

    def test_custom_values(self):
        cfg = SandboxConfig(timeout_seconds=60, memory_mb=256, cpus=0.5, network=True)
        assert cfg.timeout_seconds == 60
        assert cfg.network is True


class TestSandboxResult:
    def test_basic(self):
        r = SandboxResult(exit_code=0, stdout="ok", stderr="")
        assert r.exit_code == 0
        assert r.timed_out is False

    def test_timeout(self):
        r = SandboxResult(exit_code=-1, timed_out=True)
        assert r.timed_out is True


class TestTestCaseDetail:
    def test_basic(self):
        tc = TestCaseDetail(nodeid="test_foo.py::test_bar", outcome="passed")
        assert tc.outcome == "passed"
        assert tc.duration_seconds == 0.0
        assert tc.longrepr is None


class TestPytestResult:
    def test_defaults(self):
        r = PytestResult()
        assert r.total == 0
        assert r.passed == 0
        assert r.coverage_percent == 0.0
        assert r.test_cases == []
        assert r.timed_out is False


# ---------------------------------------------------------------------------
# Image tag
# ---------------------------------------------------------------------------


class TestImageTag:
    def test_deterministic(self, tmp_path):
        tag1 = _image_tag(tmp_path / "ws")
        tag2 = _image_tag(tmp_path / "ws")
        assert tag1 == tag2
        assert tag1.startswith("devteam-sandbox-")

    def test_different_paths_different_tags(self, tmp_path):
        tag1 = _image_tag(tmp_path / "ws1")
        tag2 = _image_tag(tmp_path / "ws2")
        assert tag1 != tag2


# ---------------------------------------------------------------------------
# check_docker
# ---------------------------------------------------------------------------


class TestCheckDocker:
    @patch("devteam.tools.sandbox.shutil.which", return_value=None)
    def test_no_docker_binary(self, mock_which):
        assert check_docker() is False

    @patch("devteam.tools.sandbox.subprocess.run")
    @patch("devteam.tools.sandbox.shutil.which", return_value="/usr/bin/docker")
    def test_docker_available(self, mock_which, mock_run):
        mock_run.return_value = MagicMock(returncode=0)
        assert check_docker() is True

    @patch("devteam.tools.sandbox.subprocess.run")
    @patch("devteam.tools.sandbox.shutil.which", return_value="/usr/bin/docker")
    def test_docker_daemon_not_running(self, mock_which, mock_run):
        mock_run.return_value = MagicMock(returncode=1)
        assert check_docker() is False


# ---------------------------------------------------------------------------
# build_sandbox_image
# ---------------------------------------------------------------------------


class TestBuildSandboxImage:
    @patch("devteam.tools.sandbox.shutil.which", return_value=None)
    def test_no_docker_raises(self, mock_which, tmp_path):
        with pytest.raises(DockerNotAvailableError):
            build_sandbox_image(tmp_path)

    @patch("devteam.tools.sandbox.subprocess.run")
    @patch("devteam.tools.sandbox.shutil.which", return_value="/usr/bin/docker")
    def test_build_success(self, mock_which, mock_run, tmp_path):
        (tmp_path / "requirements.txt").write_text("fastapi==0.115.0\n")
        mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")

        tag = build_sandbox_image(tmp_path, tag="test-image")
        assert tag == "test-image"

        # Temp files should be cleaned up
        assert not (tmp_path / "Dockerfile.devteam-sandbox").exists()
        assert not (tmp_path / "_devteam_runner.py").exists()

    @patch("devteam.tools.sandbox.subprocess.run")
    @patch("devteam.tools.sandbox.shutil.which", return_value="/usr/bin/docker")
    def test_build_failure_raises(self, mock_which, mock_run, tmp_path):
        (tmp_path / "requirements.txt").write_text("fastapi==0.115.0\n")
        mock_run.return_value = MagicMock(returncode=1, stderr="ERROR: build failed")

        with pytest.raises(SandboxBuildError, match="Docker build failed"):
            build_sandbox_image(tmp_path)

    @patch("devteam.tools.sandbox.subprocess.run")
    @patch("devteam.tools.sandbox.shutil.which", return_value="/usr/bin/docker")
    def test_temp_files_cleaned_on_error(self, mock_which, mock_run, tmp_path):
        (tmp_path / "requirements.txt").write_text("fastapi==0.115.0\n")
        mock_run.return_value = MagicMock(returncode=1, stderr="fail")

        with pytest.raises(SandboxBuildError):
            build_sandbox_image(tmp_path)

        assert not (tmp_path / "Dockerfile.devteam-sandbox").exists()
        assert not (tmp_path / "_devteam_runner.py").exists()


# ---------------------------------------------------------------------------
# run_in_sandbox
# ---------------------------------------------------------------------------


class TestRunInSandbox:
    @patch("devteam.tools.sandbox.subprocess.run")
    @patch("devteam.tools.sandbox.shutil.which", return_value="/usr/bin/docker")
    def test_success(self, mock_which, mock_run, tmp_path):
        mock_run.return_value = MagicMock(
            returncode=0,
            stdout="hello\n",
            stderr="",
        )
        result = run_in_sandbox(tmp_path, ["echo", "hello"], tag="test-img")
        assert result.exit_code == 0
        assert result.stdout == "hello\n"
        assert result.timed_out is False

    @patch("devteam.tools.sandbox.subprocess.run")
    @patch("devteam.tools.sandbox.shutil.which", return_value="/usr/bin/docker")
    def test_network_disabled(self, mock_which, mock_run, tmp_path):
        mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
        cfg = SandboxConfig(network=False)
        run_in_sandbox(tmp_path, ["true"], cfg, tag="test-img")

        call_args = mock_run.call_args[0][0]
        assert "--network" in call_args
        idx = call_args.index("--network")
        assert call_args[idx + 1] == "none"

    @patch("devteam.tools.sandbox.subprocess.run")
    @patch("devteam.tools.sandbox.shutil.which", return_value="/usr/bin/docker")
    def test_resource_limits(self, mock_which, mock_run, tmp_path):
        mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
        cfg = SandboxConfig(cpus=2.0, memory_mb=1024)
        run_in_sandbox(tmp_path, ["true"], cfg, tag="test-img")

        call_args = mock_run.call_args[0][0]
        assert "--cpus" in call_args
        assert "2.0" in call_args
        assert "--memory" in call_args
        assert "1024m" in call_args

    @patch("devteam.tools.sandbox.subprocess.run")
    @patch("devteam.tools.sandbox.shutil.which", return_value="/usr/bin/docker")
    def test_timeout(self, mock_which, mock_run, tmp_path):
        mock_run.side_effect = subprocess.TimeoutExpired(cmd="docker", timeout=10)
        cfg = SandboxConfig(timeout_seconds=10)
        result = run_in_sandbox(tmp_path, ["sleep", "999"], cfg, tag="test-img")

        assert result.timed_out is True
        assert result.exit_code == -1


# ---------------------------------------------------------------------------
# cleanup_sandbox_image
# ---------------------------------------------------------------------------


class TestCleanupSandboxImage:
    @patch("devteam.tools.sandbox.shutil.which", return_value=None)
    def test_no_docker_noop(self, mock_which, tmp_path):
        cleanup_sandbox_image(tmp_path)

    @patch("devteam.tools.sandbox.subprocess.run")
    @patch("devteam.tools.sandbox.shutil.which", return_value="/usr/bin/docker")
    def test_cleanup_runs_rmi(self, mock_which, mock_run, tmp_path):
        cleanup_sandbox_image(tmp_path, tag="custom-tag")
        mock_run.assert_called_once()
        assert "rmi" in mock_run.call_args[0][0]


# ---------------------------------------------------------------------------
# parse_pytest_output
# ---------------------------------------------------------------------------


class TestParsePytestOutput:
    def test_all_passing(self):
        json_data = {
            "exit_code": 0,
            "tests": [
                {"nodeid": "test_a.py::test_one", "outcome": "passed", "duration": 0.1},
                {"nodeid": "test_a.py::test_two", "outcome": "passed", "duration": 0.2},
            ],
        }
        output = textwrap.dedent("""\
            2 passed in 0.30s

            TOTAL          50     10    80%

            __DEVTEAM_RESULTS_JSON__
        """) + json.dumps(json_data)

        result = parse_pytest_output(output)
        assert result.total == 2
        assert result.passed == 2
        assert result.failed == 0
        assert result.coverage_percent == 80.0

    def test_mixed_results(self):
        json_data = {
            "exit_code": 1,
            "tests": [
                {"nodeid": "t.py::test_ok", "outcome": "passed", "duration": 0.1},
                {
                    "nodeid": "t.py::test_fail",
                    "outcome": "failed",
                    "duration": 0.2,
                    "longrepr": "assert 1 == 2",
                },
                {"nodeid": "t.py::test_skip", "outcome": "skipped", "duration": 0.0},
            ],
        }
        output = "1 passed, 1 failed, 1 skipped\n\n__DEVTEAM_RESULTS_JSON__\n" + json.dumps(
            json_data,
        )

        result = parse_pytest_output(output)
        assert result.total == 3
        assert result.passed == 1
        assert result.failed == 1
        assert result.skipped == 1
        assert result.test_cases[1].longrepr == "assert 1 == 2"

    def test_no_json_marker_uses_fallback(self):
        output = "3 passed, 1 failed in 1.5s"
        result = parse_pytest_output(output)
        assert result.passed == 3
        assert result.failed == 1
        assert result.total == 4

    def test_coverage_parsing(self):
        output = textwrap.dedent("""\
            Name         Stmts   Miss  Cover
            ---------------------------------
            app.py          80     12    85%
            TOTAL           80     12    85%

            __DEVTEAM_RESULTS_JSON__
            {"exit_code": 0, "tests": []}
        """)
        result = parse_pytest_output(output)
        assert result.coverage_percent == 85.0

    def test_empty_output(self):
        result = parse_pytest_output("")
        assert result.total == 0
        assert result.coverage_percent == 0.0

    def test_malformed_json(self):
        output = "__DEVTEAM_RESULTS_JSON__\n{invalid json"
        result = parse_pytest_output(output)
        assert result.total == 0  # graceful degradation


# ---------------------------------------------------------------------------
# run_tests_in_sandbox (high-level, fully mocked)
# ---------------------------------------------------------------------------


class TestRunTestsInSandbox:
    @patch("devteam.tools.sandbox.cleanup_sandbox_image")
    @patch("devteam.tools.sandbox.run_in_sandbox")
    @patch("devteam.tools.sandbox.build_sandbox_image")
    def test_success_flow(self, mock_build, mock_run, mock_cleanup, tmp_path):
        mock_build.return_value = "test-tag"
        json_data = {
            "exit_code": 0,
            "tests": [
                {"nodeid": "test_a.py::test_one", "outcome": "passed", "duration": 0.05},
            ],
        }
        mock_run.return_value = SandboxResult(
            exit_code=0,
            stdout=f"TOTAL  10  2  80%\n\n__DEVTEAM_RESULTS_JSON__\n{json.dumps(json_data)}",
        )

        result = run_tests_in_sandbox(tmp_path)
        assert result.passed == 1
        assert result.coverage_percent == 80.0
        mock_cleanup.assert_called_once()

    @patch("devteam.tools.sandbox.cleanup_sandbox_image")
    @patch("devteam.tools.sandbox.run_in_sandbox")
    @patch("devteam.tools.sandbox.build_sandbox_image")
    def test_timeout_returns_timed_out(self, mock_build, mock_run, mock_cleanup, tmp_path):
        mock_build.return_value = "test-tag"
        mock_run.return_value = SandboxResult(
            exit_code=-1,
            stdout="",
            stderr="",
            timed_out=True,
        )

        result = run_tests_in_sandbox(tmp_path)
        assert result.timed_out is True
        mock_cleanup.assert_called_once()

    @patch("devteam.tools.sandbox.cleanup_sandbox_image")
    @patch("devteam.tools.sandbox.run_in_sandbox")
    @patch("devteam.tools.sandbox.build_sandbox_image")
    def test_cleanup_always_runs(self, mock_build, mock_run, mock_cleanup, tmp_path):
        mock_build.return_value = "test-tag"
        mock_run.side_effect = RuntimeError("boom")

        with pytest.raises(RuntimeError, match="boom"):
            run_tests_in_sandbox(tmp_path)
        mock_cleanup.assert_called_once()

    @patch("devteam.tools.sandbox.cleanup_sandbox_image")
    @patch("devteam.tools.sandbox.run_in_sandbox")
    @patch("devteam.tools.sandbox.build_sandbox_image")
    def test_custom_test_paths(self, mock_build, mock_run, mock_cleanup, tmp_path):
        mock_build.return_value = "test-tag"
        mock_run.return_value = SandboxResult(
            exit_code=0,
            stdout='__DEVTEAM_RESULTS_JSON__\n{"exit_code":0,"tests":[]}',
        )

        run_tests_in_sandbox(tmp_path, test_paths=["tests/test_foo.py"])

        # Check that the test path was passed to the command
        call_args = mock_run.call_args
        command = call_args[0][1]  # second positional arg is command
        assert "tests/test_foo.py" in command


def test_dockerfile_writes_coverage_data_outside_app() -> None:
    """Regression: /app is root-owned, the non-root user cannot write .coverage there.

    Found by a real Docker run: pytest-cov crashed (SQLITE_CANTOPEN) after all tests
    passed, coverage was parsed as 0 % and a useless tester->developer loop started.
    """
    from devteam.tools.sandbox import DOCKERFILE_TEMPLATE  # noqa: PLC0415

    assert "ENV COVERAGE_FILE=/tmp/" in DOCKERFILE_TEMPLATE
    assert DOCKERFILE_TEMPLATE.index("COVERAGE_FILE") < DOCKERFILE_TEMPLATE.index("USER runner")
