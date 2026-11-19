"""Tests for devteam.evaluation.metrics (hard metrics, no LLM)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from devteam.agents.developer import render_requirements
from devteam.evaluation import metrics
from devteam.evaluation.metrics import (
    WEIGHTS,
    implemented_routes,
    normalize_route,
    route_match,
    score_code_quality,
    score_deployability,
    score_documentation,
    score_requirements_coverage,
    score_security,
    score_test_health,
    traceability_matrix,
)
from devteam.memory.workspace import Workspace
from devteam.protocol.artifacts import (
    DependencyVulnerability,
    DeploymentPackage,
    Design,
    FindingSource,
    FindingStatus,
    SecurityFinding,
    SecurityReport,
    Severity,
    Specification,
    TestCaseResult,
    TestOutcome,
    TestReport,
)

FIXTURES = Path(__file__).parent.parent / "fixtures" / "llm_recordings"


def _fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.fixture
def spec() -> Specification:
    return Specification.model_validate(_fixture("analyst_students_api.json"))


@pytest.fixture
def design() -> Design:
    return Design.model_validate(_fixture("architect_students_api.json"))


@pytest.fixture
def app_ws(tmp_path: Path) -> Workspace:
    """Reference students app + its deployment files."""
    ws = Workspace(tmp_path, "run", use_git=False)
    for path, content in _fixture("developer_students_api.json")["files"].items():
        ws.write_file(path, content)
    for f in _fixture("devops_students_api.json")["files"]:
        ws.write_file(f["path"], f["content"])
    design = Design.model_validate(_fixture("architect_students_api.json"))
    ws.write_file("requirements.txt", render_requirements(design))  # written by the Developer
    return ws


def result(name: str, outcome: TestOutcome, *req: str) -> TestCaseResult:
    return TestCaseResult(name=name, outcome=outcome, requirement_ids=list(req))


def test_weights_sum_to_100() -> None:
    assert sum(WEIGHTS.values()) == 100


class TestTraceability:
    def test_matrix(self, spec: Specification) -> None:
        tests = TestReport(
            coverage_percent=90,
            results=[
                result("test_create", TestOutcome.PASSED, "FR-001"),
                result("test_get_ok", TestOutcome.PASSED, "FR-002"),
                result("test_get_404", TestOutcome.FAILED, "FR-002"),
                result("test_update", TestOutcome.FAILED, "FR-004"),
            ],
        )
        rows = {r.requirement_id: r for r in traceability_matrix(spec, tests)}
        assert set(rows) == {r.id for r in spec.functional_requirements}
        assert rows["FR-001"].covered
        assert rows["FR-002"].covered  # one passing test is enough
        assert rows["FR-002"].test_names == ["test_get_ok", "test_get_404"]
        assert not rows["FR-004"].covered  # only failing tests
        assert not rows["FR-005"].covered  # no test at all

        dim = score_requirements_coverage(list(rows.values()))
        assert dim.score == pytest.approx(100 * 2 / 7, abs=0.01)
        assert "FR-004" in dim.details

    def test_without_tests(self, spec: Specification) -> None:
        rows = traceability_matrix(spec, None)
        assert not any(r.covered for r in rows)
        assert score_requirements_coverage(rows).score == 0
        assert score_requirements_coverage([]).score == 0


class TestTestHealth:
    def test_full_marks(self) -> None:
        report = TestReport(coverage_percent=95, results=[result("t", TestOutcome.PASSED)])
        assert score_test_health(report).score == 100

    def test_pass_rate_and_coverage(self) -> None:
        report = TestReport(
            coverage_percent=40,  # half the 80 % target
            results=[result("a", TestOutcome.PASSED), result("b", TestOutcome.FAILED)],
        )
        assert score_test_health(report).score == 50  # 50*0.5 + 50*0.5

    def test_missing(self) -> None:
        assert score_test_health(None).score == 0
        assert score_test_health(TestReport(coverage_percent=0)).score == 0


class TestCodeQuality:
    def test_reference_app_is_clean(self, app_ws: Workspace) -> None:
        dim = score_code_quality(app_ws)
        assert dim.score == 100  # FastAPI `Depends(...)` defaults are not penalized

    def test_issue_density(self, tmp_path: Path) -> None:
        ws = Workspace(tmp_path, "q", use_git=False)
        ws.write_file("app/a.py", "import os\nimport sys\nx = 1\ny = 2\n")  # 2 unused imports
        dim = score_code_quality(ws)
        assert "2 ruff issue(s) in 4 lines" in dim.details
        assert dim.score == 0  # 50 issues / 100 LOC x 5 points, floored at 0

        ws.write_file("app/a.py", "import os\n" + "".join(f"v{i} = {i}\n" for i in range(99)))
        assert score_code_quality(ws).score == 95  # 1 issue / 100 LOC

    def test_runtime_error_caps_score(self, tmp_path: Path) -> None:
        ws = Workspace(tmp_path, "q", use_git=False)
        ws.write_file("app/a.py", "\n".join(f"v{i} = {i}" for i in range(200)) + "\nprint(nope)\n")
        dim = score_code_quality(ws)
        assert dim.score == metrics.RUNTIME_ERROR_CAP
        assert "runtime error" in dim.details

    def test_no_code(self, tmp_path: Path) -> None:
        assert score_code_quality(Workspace(tmp_path, "e", use_git=False)).score == 0


class TestSecurity:
    def _finding(
        self, severity: Severity, status: FindingStatus = FindingStatus.OPEN
    ) -> SecurityFinding:
        return SecurityFinding(
            id=f"x-{severity}-{status}",
            title="t",
            severity=severity,
            source=FindingSource.BANDIT,
            file="app/a.py",
            line=1,
            status=status,
        )

    def test_penalties(self) -> None:
        report = SecurityReport(
            findings=[
                self._finding(Severity.MEDIUM),
                self._finding(Severity.LOW),
                self._finding(Severity.HIGH, FindingStatus.RESOLVED),  # not counted
            ],
            dependency_vulnerabilities=[
                DependencyVulnerability(package="p", installed_version="1", vuln_id="V"),
            ],
            verdict="pass",
        )
        assert score_security(report).score == 100 - 10 - 3 - 5

    def test_critical_and_secrets_floor_at_zero(self) -> None:
        report = SecurityReport(
            findings=[self._finding(Severity.CRITICAL), self._finding(Severity.HIGH)],
            secrets_found=2,
            verdict="fail",
        )
        dim = score_security(report)
        assert dim.score == 0
        assert "critical" in dim.details

    def test_missing(self) -> None:
        assert score_security(None).score == 0


class TestDeployability:
    def test_full(self, app_ws: Workspace) -> None:
        package = DeploymentPackage(
            files=["Dockerfile"], build_succeeded=True, smoke_test_passed=True
        )
        dim = score_deployability(app_ws, package)
        assert dim.score == 100
        assert "CI valid" in dim.details

    def test_unverified_build(self, app_ws: Workspace) -> None:
        package = DeploymentPackage(files=["Dockerfile"], build_succeeded=False)
        assert score_deployability(app_ws, package).score == 20  # only the CI file

    def test_broken_ci(self, app_ws: Workspace) -> None:
        app_ws.write_file(".github/workflows/ci.yml", "jobs: {}\n")
        package = DeploymentPackage(
            files=["Dockerfile"], build_succeeded=True, smoke_test_passed=True
        )
        dim = score_deployability(app_ws, package)
        assert dim.score == 80
        assert "CI issues" in dim.details

    def test_missing(self, app_ws: Workspace) -> None:
        assert score_deployability(app_ws, None).score == 0


class TestRoutesAndDocumentation:
    def test_normalize(self) -> None:
        assert normalize_route("get", "/students/{student_id}/") == "GET /students/{}"
        assert normalize_route("POST", "") == "POST /"

    def test_implemented_routes_apply_router_prefix(self, app_ws: Workspace) -> None:
        assert implemented_routes(app_ws) == {
            "GET /health",
            "POST /students",
            "GET /students",
            "GET /students/{}",
            "PUT /students/{}",
            "DELETE /students/{}",
        }

    def test_app_decorators(self, tmp_path: Path) -> None:
        ws = Workspace(tmp_path, "r", use_git=False)
        ws.write_file(
            "app/main.py",
            "from fastapi import FastAPI\napp = FastAPI()\n\n@app.get('/items/{item_id}')\n"
            "async def item(item_id: int):\n    return {}\n\n"
            "@app.on_event('startup')\ndef s():\n    pass\n",
        )
        assert implemented_routes(ws) == {"GET /items/{}"}

    def test_route_match(self) -> None:
        assert route_match({"GET /a", "POST /a"}, {"GET /a"}) == 0.5
        assert route_match(set(), set()) == 1.0

    def test_documentation_full(self, app_ws: Workspace, design: Design) -> None:
        dim = score_documentation(app_ws, design)
        assert dim.score == 100
        assert "contract <-> routes 100%" in dim.details

    def test_documentation_gaps(self, app_ws: Workspace, design: Design) -> None:
        app_ws.delete_file("README.md")
        app_ws.delete_file("app/routers/health.py")  # route + manifest file missing
        dim = score_documentation(app_ws, design)
        assert "README missing" in dim.details
        assert "missing routes: GET /health" in dim.details
        assert dim.score < 70

    def test_documentation_without_design(self, app_ws: Workspace) -> None:
        assert score_documentation(app_ws, None).score == 30
