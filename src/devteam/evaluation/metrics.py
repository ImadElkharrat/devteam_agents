"""Hard quality metrics of a run (plan §8.1), computed without any LLM.

Each ``score_*`` function returns a :class:`DimensionScore` (0-100) with a short
human-readable ``details`` string explaining how the score was obtained.

| Dimension                    | Weight | Source                                        |
|------------------------------|--------|-----------------------------------------------|
| Requirements coverage        | 20     | Specification + TestReport (traceability)     |
| Test health                  | 20     | TestReport (pass rate, coverage vs target)    |
| Code quality                 | 15     | ruff on the generated code                    |
| Security                     | 20     | SecurityReport (open findings by severity)    |
| Deployability                | 15     | DeploymentPackage + CI workflow               |
| Documentation & consistency  | 10     | README, design <-> code (manifest, routes)      |
"""

import ast
import json
import re
import subprocess
import sys

from devteam.agents.devops import CI_WORKFLOW, check_ci_workflow
from devteam.memory.workspace import Workspace
from devteam.protocol.artifacts import (
    DeploymentPackage,
    Design,
    DimensionScore,
    FindingStatus,
    SecurityReport,
    Severity,
    Specification,
    TestOutcome,
    TestReport,
    TraceabilityRow,
)

REQUIREMENTS_COVERAGE = "requirements_coverage"
TEST_HEALTH = "test_health"
CODE_QUALITY = "code_quality"
SECURITY = "security"
DEPLOYABILITY = "deployability"
DOCUMENTATION = "documentation_consistency"

WEIGHTS: dict[str, float] = {
    REQUIREMENTS_COVERAGE: 20,
    TEST_HEALTH: 20,
    CODE_QUALITY: 15,
    SECURITY: 20,
    DEPLOYABILITY: 15,
    DOCUMENTATION: 10,
}

# Points removed from the security score per open finding.
SEVERITY_PENALTY: dict[Severity, float] = {
    Severity.CRITICAL: 40,
    Severity.HIGH: 25,
    Severity.MEDIUM: 10,
    Severity.LOW: 3,
    Severity.INFO: 0,
}
SECRET_PENALTY = 25

# Ruff rules for the quality score: errors, bugs, simplifications and complexity.
QUALITY_RULES = "E,F,W,B,C4,SIM,C90,UP,PL"
# B008 flags `Depends(...)` / `Query(...)` defaults: the idiomatic FastAPI style.
QUALITY_IGNORED = "B008"
QUALITY_LINE_LENGTH = 100  # same convention as this project
QUALITY_PENALTY_PER_ISSUE_PER_100_LOC = 5
RUNTIME_ERROR_CODES = {"F821", "F822", "F823", "E999"}  # code that cannot run
RUNTIME_ERROR_CAP = 40.0

HTTP_METHODS = ("get", "post", "put", "patch", "delete")


def _dimension(name: str, score: float, details: str) -> DimensionScore:
    return DimensionScore(
        name=name,
        weight=WEIGHTS[name],
        score=round(max(0.0, min(100.0, score)), 2),
        details=details,
    )


def _app_python_files(ws: Workspace) -> list[str]:
    return [
        p
        for p in ws.list_files()
        if p.endswith(".py") and not p.startswith("tests/") and "/tests/" not in p
    ]


# ---------------------------------------------------------------------------
# Requirements coverage + traceability
# ---------------------------------------------------------------------------


def traceability_matrix(spec: Specification, tests: TestReport | None) -> list[TraceabilityRow]:
    """One row per functional requirement: which tests reference it, is one passing?"""
    rows: list[TraceabilityRow] = []
    results = tests.results if tests else []
    for requirement in spec.functional_requirements:
        linked = [r for r in results if requirement.id in r.requirement_ids]
        rows.append(
            TraceabilityRow(
                requirement_id=requirement.id,
                test_names=[r.name for r in linked],
                covered=any(r.outcome == TestOutcome.PASSED for r in linked),
            ),
        )
    return rows


def score_requirements_coverage(rows: list[TraceabilityRow]) -> DimensionScore:
    if not rows:
        return _dimension(REQUIREMENTS_COVERAGE, 0, "No functional requirements to trace")
    covered = sum(r.covered for r in rows)
    missing = [r.requirement_id for r in rows if not r.covered]
    details = f"{covered}/{len(rows)} functional requirements have a passing test"
    if missing:
        details += f" (uncovered: {', '.join(missing)})"
    return _dimension(REQUIREMENTS_COVERAGE, 100 * covered / len(rows), details)


# ---------------------------------------------------------------------------
# Test health
# ---------------------------------------------------------------------------


def score_test_health(tests: TestReport | None) -> DimensionScore:
    """Half pass rate, half coverage relative to the target (capped at 100 %)."""
    if tests is None or tests.total == 0:
        return _dimension(TEST_HEALTH, 0, "No test report")
    coverage_ratio = min(1.0, tests.coverage_percent / tests.coverage_threshold)
    score = 50 * tests.pass_rate + 50 * coverage_ratio
    details = (
        f"{tests.passed}/{tests.total} passed ({tests.pass_rate:.0%}), coverage "
        f"{tests.coverage_percent:.0f}% vs target {tests.coverage_threshold:.0f}%"
    )
    return _dimension(TEST_HEALTH, score, details)


# ---------------------------------------------------------------------------
# Code quality
# ---------------------------------------------------------------------------


def ruff_issues(ws: Workspace, files: list[str]) -> list[dict[str, object]]:
    if not files:
        return []
    result = subprocess.run(  # noqa: S603 - fixed executable and arguments
        [
            sys.executable,
            "-m",
            "ruff",
            "check",
            "--isolated",
            "--no-cache",
            "--output-format",
            "json",
            "--select",
            QUALITY_RULES,
            "--ignore",
            QUALITY_IGNORED,
            "--line-length",
            str(QUALITY_LINE_LENGTH),
            "--target-version",
            "py311",
            "--",
            *files,
        ],
        cwd=ws.root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if result.returncode not in (0, 1):
        raise RuntimeError(f"ruff failed: {result.stderr.strip()}")
    issues: list[dict[str, object]] = json.loads(result.stdout or "[]")
    return issues


def score_code_quality(ws: Workspace) -> DimensionScore:
    """Ruff issue density; code that cannot run (undefined names, syntax) is capped."""
    files = _app_python_files(ws)
    if not files:
        return _dimension(CODE_QUALITY, 0, "No application code")
    loc = sum(
        1
        for path in files
        for line in ws.read_file(path).splitlines()
        if line.strip() and not line.strip().startswith("#")
    )
    issues = ruff_issues(ws, files)
    density = 100 * len(issues) / max(loc, 1)
    score = 100 - QUALITY_PENALTY_PER_ISSUE_PER_100_LOC * density
    runtime_errors = [i for i in issues if i.get("code") in RUNTIME_ERROR_CODES]
    if runtime_errors:
        score = min(score, RUNTIME_ERROR_CAP)
    details = f"{len(issues)} ruff issue(s) in {loc} lines ({density:.1f}/100 LOC)"
    if runtime_errors:
        details += f"; {len(runtime_errors)} runtime error(s) -> capped at {RUNTIME_ERROR_CAP:.0f}"
    return _dimension(CODE_QUALITY, score, details)


# ---------------------------------------------------------------------------
# Security
# ---------------------------------------------------------------------------


def score_security(report: SecurityReport | None) -> DimensionScore:
    if report is None:
        return _dimension(SECURITY, 0, "No security report")
    open_findings = [f for f in report.findings if f.status == FindingStatus.OPEN]
    penalty = sum(SEVERITY_PENALTY[f.severity] for f in open_findings)
    penalty += sum(SEVERITY_PENALTY[v.severity] / 2 for v in report.dependency_vulnerabilities)
    penalty += SECRET_PENALTY * report.secrets_found
    by_severity = {
        s.value: n for s in Severity if (n := sum(1 for f in open_findings if f.severity == s))
    }
    details = (
        f"verdict {report.verdict}; open findings {by_severity or 'none'}; "
        f"{len(report.dependency_vulnerabilities)} dependency vuln(s); "
        f"{report.secrets_found} secret(s)"
    )
    return _dimension(SECURITY, 100 - penalty, details)


# ---------------------------------------------------------------------------
# Deployability
# ---------------------------------------------------------------------------


def score_deployability(ws: Workspace, package: DeploymentPackage | None) -> DimensionScore:
    """Build 40 + container healthy 40 + valid CI workflow 20."""
    if package is None:
        return _dimension(DEPLOYABILITY, 0, "No deployment package")
    score = 0.0
    parts: list[str] = []
    if package.build_succeeded:
        score += 40
        parts.append("docker build OK")
    else:
        parts.append("docker build not verified/failed")
    if package.smoke_test_passed:
        score += 40
        parts.append("GET /health 200")
    ci_path = package.ci_workflow_path or CI_WORKFLOW
    if ws.exists(ci_path):
        problems = check_ci_workflow(ws.read_file(ci_path))
        if not problems:
            score += 20
            parts.append("CI valid")
        else:
            parts.append(f"CI issues: {'; '.join(problems)}")
    else:
        parts.append("no CI workflow")
    return _dimension(DEPLOYABILITY, score, ", ".join(parts))


# ---------------------------------------------------------------------------
# Documentation & design ↔ code consistency
# ---------------------------------------------------------------------------


def normalize_route(method: str, path: str) -> str:
    """``GET /students/{student_id}/`` → ``GET /students/{}``."""
    path = re.sub(r"\{[^}]*\}", "{}", path.strip())
    path = "/" + path.strip("/")
    return f"{method.upper()} {path}"


def _router_prefixes(tree: ast.Module) -> dict[str, str]:
    """``router = APIRouter(prefix="/students")`` → {"router": "/students"}."""
    prefixes: dict[str, str] = {}
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Call)
            and getattr(node.value.func, "id", getattr(node.value.func, "attr", "")) == "APIRouter"
        ):
            prefix = next(
                (
                    kw.value.value
                    for kw in node.value.keywords
                    if kw.arg == "prefix"
                    and isinstance(kw.value, ast.Constant)
                    and isinstance(kw.value.value, str)
                ),
                "",
            )
            for target in node.targets:
                if isinstance(target, ast.Name):
                    prefixes[target.id] = prefix
    return prefixes


def implemented_routes(ws: Workspace) -> set[str]:
    """Routes declared with ``@app.get(...)`` / ``@router.post(...)`` (static, via AST).

    Router prefixes given in ``APIRouter(prefix=...)`` are applied. Prefixes added
    in ``include_router(..., prefix=...)`` are not resolved (documented limitation).
    """
    routes: set[str] = set()
    for path in _app_python_files(ws):
        try:
            tree = ast.parse(ws.read_file(path))
        except SyntaxError:
            continue
        prefixes = _router_prefixes(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for deco in node.decorator_list:
                if not (
                    isinstance(deco, ast.Call)
                    and isinstance(deco.func, ast.Attribute)
                    and deco.func.attr in HTTP_METHODS
                    and isinstance(deco.func.value, ast.Name)
                ):
                    continue
                first = deco.args[0] if deco.args else None
                route = first.value if isinstance(first, ast.Constant) else ""
                if not isinstance(route, str):
                    continue
                prefix = prefixes.get(deco.func.value.id, "")
                routes.add(normalize_route(deco.func.attr, prefix + route))
    return routes


def route_match(expected: set[str], implemented: set[str]) -> float:
    """Jaccard similarity between two normalized route sets (1.0 when both empty)."""
    if not expected and not implemented:
        return 1.0
    return len(expected & implemented) / len(expected | implemented)


def score_documentation(ws: Workspace, design: Design | None) -> DimensionScore:
    """README 30 + API contract ↔ implemented routes 50 + manifest files present 20."""
    score = 0.0
    parts: list[str] = []
    if ws.exists("README.md") and len(ws.read_file("README.md").strip()) > 100:  # noqa: PLR2004
        score += 30
        parts.append("README present")
    else:
        parts.append("README missing or empty")
    if design is None:
        parts.append("no design to compare")
        return _dimension(DOCUMENTATION, score, ", ".join(parts))

    expected = {normalize_route(e.method, e.path) for e in design.api_contract}
    implemented = implemented_routes(ws)
    match = route_match(expected, implemented)
    score += 50 * match
    parts.append(f"contract <-> routes {match:.0%}")
    missing_routes = sorted(expected - implemented)
    if missing_routes:
        parts.append(f"missing routes: {', '.join(missing_routes)}")

    manifest = [f.path for f in design.file_manifest]
    present = [p for p in manifest if ws.exists(p)]
    score += 20 * len(present) / max(len(manifest), 1)
    parts.append(f"{len(present)}/{len(manifest)} manifest files")
    return _dimension(DOCUMENTATION, score, ", ".join(parts))
