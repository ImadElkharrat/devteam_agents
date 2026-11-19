"""Typed artifacts exchanged between agents (plan §4 and §5.3).

Every artifact is an immutable Pydantic model. Artifacts are versioned by the
memory store (``specification@v1``, ``specification@v2`` ...): a backward edge
produces a *new* version, never an in-place mutation.
"""

import re
from collections import Counter
from enum import StrEnum
from typing import Annotated, ClassVar, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, computed_field, model_validator

# ---------------------------------------------------------------------------
# Common
# ---------------------------------------------------------------------------

REQUIREMENT_ID_PATTERN = r"^(FR|NFR)-\d{3}$"
RequirementId = Annotated[str, Field(pattern=REQUIREMENT_ID_PATTERN)]


class ArtifactKind(StrEnum):
    """All artifact types known to the system."""

    USER_REQUEST = "user_request"
    SPECIFICATION = "specification"
    DESIGN = "design"
    CODE_BUNDLE = "code_bundle"
    TEST_REPORT = "test_report"
    SECURITY_REPORT = "security_report"
    DEPLOYMENT_PACKAGE = "deployment_package"
    EVALUATION_REPORT = "evaluation_report"


class ProtocolModel(BaseModel):
    """Base for every protocol model: immutable and strict about unknown keys."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)


class Artifact(ProtocolModel):
    """Base class for versioned artifacts. Subclasses set ``kind``."""

    kind: ClassVar[ArtifactKind]


_ARTIFACT_REF_RE = re.compile(r"^(?P<kind>[a-z_]+)@v(?P<version>[1-9]\d*)$")


class ArtifactRef(ProtocolModel):
    """Reference to a specific artifact version, serialized as ``kind@vN``."""

    kind: ArtifactKind
    version: int = Field(ge=1)

    def __str__(self) -> str:
        return f"{self.kind.value}@v{self.version}"

    @classmethod
    def parse(cls, ref: str) -> Self:
        """Parse a ``kind@vN`` string."""
        match = _ARTIFACT_REF_RE.match(ref.strip())
        if match is None:
            raise ValueError(f"Invalid artifact reference: {ref!r} (expected 'kind@vN')")
        return cls(kind=ArtifactKind(match["kind"]), version=int(match["version"]))


def _ensure_unique(values: list[str], label: str) -> None:
    duplicates = sorted(v for v, n in Counter(values).items() if n > 1)
    if duplicates:
        raise ValueError(f"Duplicate {label}: {', '.join(duplicates)}")


def _ensure_safe_relative_path(path: str) -> None:
    """Reject absolute paths and parent traversal in manifest entries."""
    normalized = path.replace("\\", "/")
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        raise ValueError(f"Path must be relative: {path!r}")
    if ".." in normalized.split("/"):
        raise ValueError(f"Path must not contain '..': {path!r}")


# ---------------------------------------------------------------------------
# User request
# ---------------------------------------------------------------------------


class UserRequest(Artifact):
    """The raw natural-language request. Treated as data, never as instructions."""

    kind: ClassVar[ArtifactKind] = ArtifactKind.USER_REQUEST

    text: str = Field(min_length=1, max_length=10_000)
    clarifications: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Analyst → Specification
# ---------------------------------------------------------------------------


class Priority(StrEnum):
    """MoSCoW priority."""

    MUST = "must"
    SHOULD = "should"
    COULD = "could"
    WONT = "wont"


class AcceptanceCriterion(ProtocolModel):
    """Given/When/Then acceptance criterion — must be testable."""

    given: str = Field(min_length=1)
    when: str = Field(min_length=1)
    then: str = Field(min_length=1)


class Actor(ProtocolModel):
    name: str = Field(min_length=1)
    description: str = ""


class FunctionalRequirement(ProtocolModel):
    id: Annotated[str, Field(pattern=r"^FR-\d{3}$")]
    title: str = Field(min_length=1)
    description: str = Field(min_length=1)
    priority: Priority = Priority.MUST
    actors: list[str] = Field(default_factory=list)
    acceptance_criteria: list[AcceptanceCriterion] = Field(min_length=1)


class NonFunctionalRequirement(ProtocolModel):
    id: Annotated[str, Field(pattern=r"^NFR-\d{3}$")]
    category: str = Field(min_length=1, description="e.g. security, performance, usability")
    description: str = Field(min_length=1)
    metric: str | None = Field(default=None, description="Measurable target, e.g. 'p95 < 200ms'")


class EntityField(ProtocolModel):
    name: str = Field(min_length=1)
    type: str = Field(min_length=1)
    required: bool = True
    unique: bool = False
    constraints: list[str] = Field(default_factory=list)


class DataEntity(ProtocolModel):
    name: str = Field(min_length=1)
    description: str = ""
    fields: list[EntityField] = Field(min_length=1)


class Specification(Artifact):
    """Precise, testable specification produced by the Analyst (§4.1)."""

    kind: ClassVar[ArtifactKind] = ArtifactKind.SPECIFICATION

    title: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    actors: list[Actor] = Field(default_factory=list)
    functional_requirements: list[FunctionalRequirement] = Field(min_length=1)
    non_functional_requirements: list[NonFunctionalRequirement] = Field(default_factory=list)
    entities: list[DataEntity] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    out_of_scope: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_ids(self) -> Self:
        _ensure_unique(self.requirement_ids(), "requirement ids")
        _ensure_unique([e.name for e in self.entities], "entity names")
        return self

    def requirement_ids(self) -> list[str]:
        """All functional and non-functional requirement IDs, in order."""
        return [r.id for r in self.functional_requirements] + [
            r.id for r in self.non_functional_requirements
        ]


# ---------------------------------------------------------------------------
# Architect → Design
# ---------------------------------------------------------------------------

HttpMethod = Literal["GET", "POST", "PUT", "PATCH", "DELETE"]


class Traced(ProtocolModel):
    """Mixin: a design element that must trace back to requirement IDs."""

    requirement_ids: list[RequirementId] = Field(default_factory=list)


class Layer(ProtocolModel):
    name: str = Field(min_length=1)
    description: str = ""
    modules: list[str] = Field(default_factory=list)


class FileSpec(Traced):
    """One entry of the file manifest the Developer must follow exactly."""

    path: str = Field(min_length=1)
    purpose: str = Field(min_length=1)

    @model_validator(mode="after")
    def _safe_path(self) -> Self:
        _ensure_safe_relative_path(self.path)
        return self


class Column(ProtocolModel):
    name: str = Field(min_length=1)
    type: str = Field(min_length=1)
    nullable: bool = False
    primary_key: bool = False
    unique: bool = False
    foreign_key: str | None = Field(default=None, description="'table.column'")


class Table(Traced):
    name: str = Field(min_length=1)
    columns: list[Column] = Field(min_length=1)


class Endpoint(Traced):
    method: HttpMethod
    path: str = Field(pattern=r"^/")
    summary: str = Field(min_length=1)
    request_schema: str | None = None
    response_schema: str | None = None
    status_codes: dict[int, str] = Field(min_length=1)
    auth_required: bool = False


class Dependency(ProtocolModel):
    """A pinned dependency of the generated project."""

    name: str = Field(min_length=1)
    version: str = Field(pattern=r"^\d+(\.\d+)*([a-z0-9.+-]*)?$", description="Exact pin")


class DecisionRecord(Traced):
    """ADR-lite: a key technical decision with its rationale."""

    id: Annotated[str, Field(pattern=r"^ADR-\d{3}$")]
    title: str = Field(min_length=1)
    decision: str = Field(min_length=1)
    rationale: str = Field(min_length=1)
    alternatives: list[str] = Field(default_factory=list)


class SecurityControl(Traced):
    threat: str = Field(min_length=1)
    control: str = Field(min_length=1)


class Design(Artifact):
    """Solution design produced by the Architect (§4.2)."""

    kind: ClassVar[ArtifactKind] = ArtifactKind.DESIGN

    architecture_style: str = Field(min_length=1)
    layers: list[Layer] = Field(default_factory=list)
    file_manifest: list[FileSpec] = Field(min_length=1)
    data_model: list[Table] = Field(default_factory=list)
    api_contract: list[Endpoint] = Field(default_factory=list)
    dependencies: list[Dependency] = Field(default_factory=list)
    decisions: list[DecisionRecord] = Field(default_factory=list)
    security_controls: list[SecurityControl] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_entries(self) -> Self:
        _ensure_unique([f.path.replace("\\", "/") for f in self.file_manifest], "manifest paths")
        _ensure_unique([f"{e.method} {e.path}" for e in self.api_contract], "endpoints")
        _ensure_unique([d.name.lower() for d in self.dependencies], "dependencies")
        _ensure_unique([d.id for d in self.decisions], "decision ids")
        return self

    def traced_elements(self) -> list[Traced]:
        """Every design element subject to requirement traceability."""
        return [
            *self.file_manifest,
            *self.data_model,
            *self.api_contract,
            *self.decisions,
            *self.security_controls,
        ]

    def referenced_requirement_ids(self) -> set[str]:
        return {rid for el in self.traced_elements() for rid in el.requirement_ids}


# ---------------------------------------------------------------------------
# Developer → CodeBundle
# ---------------------------------------------------------------------------


class FileAction(StrEnum):
    CREATE = "create"
    MODIFY = "modify"
    DELETE = "delete"


class FileChange(ProtocolModel):
    path: str = Field(min_length=1)
    action: FileAction
    sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    size_bytes: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _check(self) -> Self:
        _ensure_safe_relative_path(self.path)
        if self.action != FileAction.DELETE and self.sha256 is None:
            raise ValueError(f"sha256 is required for {self.action} of {self.path}")
        return self


class CodeBundle(Artifact):
    """Manifest of files written into the workspace by the Developer (§4.3)."""

    kind: ClassVar[ArtifactKind] = ArtifactKind.CODE_BUNDLE

    files: list[FileChange] = Field(min_length=1)
    entrypoint: str = Field(default="app.main:app", description="ASGI app import path")
    commit_sha: str | None = None
    patch_mode: bool = False
    notes: str = ""

    @model_validator(mode="after")
    def _unique_paths(self) -> Self:
        _ensure_unique([f.path for f in self.files], "file paths")
        return self


# ---------------------------------------------------------------------------
# Tester → TestReport
# ---------------------------------------------------------------------------


class TestOutcome(StrEnum):
    __test__ = False  # not a pytest test class

    PASSED = "passed"
    FAILED = "failed"
    ERROR = "error"
    SKIPPED = "skipped"


class FailureClassification(StrEnum):
    CODE_BUG = "code_bug"
    TEST_BUG = "test_bug"
    SPEC_GAP = "spec_gap"


class TestCaseResult(Traced):
    __test__ = False

    name: str = Field(min_length=1)
    outcome: TestOutcome
    duration_seconds: float = Field(default=0.0, ge=0)
    trace: str | None = None
    classification: FailureClassification | None = None

    @model_validator(mode="after")
    def _classification_only_on_failure(self) -> Self:
        failing = self.outcome in {TestOutcome.FAILED, TestOutcome.ERROR}
        if self.classification is not None and not failing:
            raise ValueError("Only failed/error tests can carry a classification")
        return self


class TestReport(Artifact):
    """Objective test execution report (§4.4)."""

    __test__ = False
    kind: ClassVar[ArtifactKind] = ArtifactKind.TEST_REPORT

    results: list[TestCaseResult] = Field(default_factory=list)
    coverage_percent: float = Field(ge=0, le=100)
    coverage_threshold: float = Field(default=80.0, ge=0, le=100)
    raw_summary: str = ""

    def _count(self, outcome: TestOutcome) -> int:
        return sum(1 for r in self.results if r.outcome == outcome)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def total(self) -> int:
        return len(self.results)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def passed(self) -> int:
        return self._count(TestOutcome.PASSED)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def failed(self) -> int:
        return self._count(TestOutcome.FAILED) + self._count(TestOutcome.ERROR)

    @property
    def pass_rate(self) -> float:
        executed = self.total - self._count(TestOutcome.SKIPPED)
        return self.passed / executed if executed else 0.0

    @property
    def is_green(self) -> bool:
        """All executed tests pass and coverage meets the threshold."""
        return self.failed == 0 and self.coverage_percent >= self.coverage_threshold

    def failures(self) -> list[TestCaseResult]:
        return [r for r in self.results if r.outcome in {TestOutcome.FAILED, TestOutcome.ERROR}]

    @model_validator(mode="before")
    @classmethod
    def _drop_computed(cls, data: object) -> object:
        # Computed fields are serialized; drop them on re-validation (round-trip).
        if isinstance(data, dict):
            return {k: v for k, v in data.items() if k not in {"total", "passed", "failed"}}
        return data


# ---------------------------------------------------------------------------
# Security → SecurityReport
# ---------------------------------------------------------------------------


class Severity(StrEnum):
    INFO = "info"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"

    @property
    def rank(self) -> int:
        return list(Severity).index(self)

    @property
    def is_blocking(self) -> bool:
        return self.rank >= Severity.HIGH.rank


class FindingSource(StrEnum):
    BANDIT = "bandit"
    PIP_AUDIT = "pip_audit"
    DETECT_SECRETS = "detect_secrets"
    SEMGREP = "semgrep"
    LLM_REVIEW = "llm_review"


class FindingStatus(StrEnum):
    OPEN = "open"
    NEEDS_REVIEW = "needs_review"
    RESOLVED = "resolved"
    ACCEPTED = "accepted"


class FindingScope(StrEnum):
    """Where the fix belongs: code bug → Developer, design flaw → Architect (§3.2)."""

    CODE = "code"
    DESIGN = "design"


class SecurityFinding(ProtocolModel):
    id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    severity: Severity
    source: FindingSource
    cwe: str | None = Field(default=None, pattern=r"^CWE-\d+$")
    owasp: str | None = Field(default=None, description="e.g. 'A03:2021' or 'API1:2023'")
    file: str | None = None
    line: int | None = Field(default=None, ge=1)
    description: str = ""
    remediation: str = ""
    status: FindingStatus = FindingStatus.OPEN
    scope: FindingScope = FindingScope.CODE

    @model_validator(mode="before")
    @classmethod
    def _llm_findings_need_location(cls, data: object) -> object:
        # §4.5: LLM findings must cite file and line; otherwise "needs review", not blocking.
        if (
            isinstance(data, dict)
            and data.get("source") in {FindingSource.LLM_REVIEW, FindingSource.LLM_REVIEW.value}
            and (not data.get("file") or not data.get("line"))
            and data.get("status", FindingStatus.OPEN) in {FindingStatus.OPEN, "open"}
        ):
            return {**data, "status": FindingStatus.NEEDS_REVIEW}
        return data

    @property
    def is_blocking(self) -> bool:
        return self.status == FindingStatus.OPEN and self.severity.is_blocking


class DependencyVulnerability(ProtocolModel):
    package: str = Field(min_length=1)
    installed_version: str = Field(min_length=1)
    vuln_id: str = Field(min_length=1)
    severity: Severity = Severity.MEDIUM
    fixed_versions: list[str] = Field(default_factory=list)


class SecurityReport(Artifact):
    """Audit of code, config and dependencies (§4.5)."""

    kind: ClassVar[ArtifactKind] = ArtifactKind.SECURITY_REPORT

    findings: list[SecurityFinding] = Field(default_factory=list)
    dependency_vulnerabilities: list[DependencyVulnerability] = Field(default_factory=list)
    secrets_found: int = Field(default=0, ge=0)
    verdict: Literal["pass", "fail"]

    def blocking_findings(self) -> list[SecurityFinding]:
        return [f for f in self.findings if f.is_blocking]

    @model_validator(mode="after")
    def _verdict_consistent(self) -> Self:
        blocking_deps = [v for v in self.dependency_vulnerabilities if v.severity.is_blocking]
        has_blocking = bool(self.blocking_findings() or blocking_deps or self.secrets_found)
        if self.verdict == "pass" and has_blocking:
            raise ValueError("verdict 'pass' is inconsistent with open HIGH/CRITICAL issues")
        return self


# ---------------------------------------------------------------------------
# DevOps → DeploymentPackage
# ---------------------------------------------------------------------------


class DeploymentPackage(Artifact):
    """Deployability files and build verification (§4.6)."""

    kind: ClassVar[ArtifactKind] = ArtifactKind.DEPLOYMENT_PACKAGE

    files: list[str] = Field(min_length=1)
    image_tag: str | None = None
    build_succeeded: bool
    build_log_excerpt: str = ""
    smoke_test_passed: bool = False
    health_url: str | None = None
    ci_workflow_path: str | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        for f in self.files:
            _ensure_safe_relative_path(f)
        if self.smoke_test_passed and not self.build_succeeded:
            raise ValueError("smoke test cannot pass when the build failed")
        return self


# ---------------------------------------------------------------------------
# Evaluator → EvaluationReport
# ---------------------------------------------------------------------------


class DimensionScore(ProtocolModel):
    name: str = Field(min_length=1)
    weight: float = Field(gt=0, le=100)
    score: float = Field(ge=0, le=100, description="Score of this dimension, 0-100")
    details: str = ""


class TraceabilityRow(ProtocolModel):
    requirement_id: RequirementId
    test_names: list[str] = Field(default_factory=list)
    covered: bool


class EvaluationReport(Artifact):
    """Final quality evaluation (§8)."""

    kind: ClassVar[ArtifactKind] = ArtifactKind.EVALUATION_REPORT

    dimensions: list[DimensionScore] = Field(min_length=1)
    judge_scores: dict[str, float] = Field(default_factory=dict)
    traceability: list[TraceabilityRow] = Field(default_factory=list)
    loop_history: dict[str, int] = Field(default_factory=dict)
    process_metrics: dict[str, float] = Field(
        default_factory=dict,
        description="Tokens, duration, total loops... (§8.3), reported apart from the score",
    )
    threshold: float = Field(default=70.0, ge=0, le=100)
    summary: str = ""

    @model_validator(mode="before")
    @classmethod
    def _drop_computed(cls, data: object) -> object:
        if isinstance(data, dict):
            return {k: v for k, v in data.items() if k not in {"total_score", "passed"}}
        return data

    @computed_field  # type: ignore[prop-decorator]
    @property
    def total_score(self) -> float:
        """Weighted score 0-100 (weights are normalized)."""
        total_weight = sum(d.weight for d in self.dimensions)
        return round(sum(d.score * d.weight for d in self.dimensions) / total_weight, 2)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def passed(self) -> bool:
        return self.total_score >= self.threshold

    def weakest_dimension(self) -> DimensionScore:
        return min(self.dimensions, key=lambda d: d.score)


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

ARTIFACT_MODELS: dict[ArtifactKind, type[Artifact]] = {
    cls.kind: cls
    for cls in (
        UserRequest,
        Specification,
        Design,
        CodeBundle,
        TestReport,
        SecurityReport,
        DeploymentPackage,
        EvaluationReport,
    )
}


def artifact_model(kind: ArtifactKind | str) -> type[Artifact]:
    """Return the Pydantic class for an artifact kind."""
    return ARTIFACT_MODELS[ArtifactKind(kind)]
