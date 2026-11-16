"""Tests for devteam.protocol.artifacts."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from devteam.protocol.artifacts import (
    ARTIFACT_MODELS,
    AcceptanceCriterion,
    ArtifactKind,
    ArtifactRef,
    CodeBundle,
    DependencyVulnerability,
    DeploymentPackage,
    Design,
    DimensionScore,
    EvaluationReport,
    FailureClassification,
    FileAction,
    FileChange,
    FileSpec,
    FindingSource,
    FindingStatus,
    FunctionalRequirement,
    SecurityFinding,
    SecurityReport,
    Severity,
    Specification,
    TestCaseResult,
    TestOutcome,
    TestReport,
    UserRequest,
    artifact_model,
)

SHA = "a" * 64


class TestArtifactRef:
    def test_roundtrip(self) -> None:
        ref = ArtifactRef(kind=ArtifactKind.SPECIFICATION, version=2)
        assert str(ref) == "specification@v2"
        assert ArtifactRef.parse("specification@v2") == ref

    @pytest.mark.parametrize("bad", ["spec", "specification@v0", "unknown@v1", "design@2"])
    def test_invalid(self, bad: str) -> None:
        with pytest.raises(ValueError):  # noqa: PT011
            ArtifactRef.parse(bad)


class TestRegistry:
    def test_every_kind_has_a_model(self) -> None:
        assert set(ARTIFACT_MODELS) == set(ArtifactKind)
        for kind, model in ARTIFACT_MODELS.items():
            assert model.kind == kind
        assert artifact_model("design") is Design


class TestImmutabilityAndStrictness:
    def test_frozen(self) -> None:
        req = UserRequest(text="Create a student management API")
        with pytest.raises(ValidationError):
            req.text = "other"  # type: ignore[misc]

    def test_extra_fields_rejected(self) -> None:
        with pytest.raises(ValidationError, match="Extra inputs"):
            UserRequest.model_validate({"text": "x", "hack": 1})

    def test_empty_request_rejected(self) -> None:
        with pytest.raises(ValidationError):
            UserRequest(text="   ")


class TestSpecification:
    def test_json_roundtrip(self, sample_spec: Specification) -> None:
        restored = Specification.model_validate_json(sample_spec.model_dump_json())
        assert restored == sample_spec
        assert restored.requirement_ids() == ["FR-001", "FR-002", "NFR-001"]

    def test_requirement_needs_acceptance_criteria(self) -> None:
        with pytest.raises(ValidationError):
            FunctionalRequirement(id="FR-001", title="t", description="d", acceptance_criteria=[])

    def test_bad_requirement_id(self) -> None:
        ac = AcceptanceCriterion(given="g", when="w", then="t")
        with pytest.raises(ValidationError):
            FunctionalRequirement(id="REQ-1", title="t", description="d", acceptance_criteria=[ac])

    def test_duplicate_ids_rejected(self, sample_spec: Specification) -> None:
        data = sample_spec.model_dump()
        data["functional_requirements"][1]["id"] = "FR-001"
        with pytest.raises(ValidationError, match="Duplicate requirement ids: FR-001"):
            Specification.model_validate(data)


class TestDesign:
    def test_roundtrip_and_traceability(self, sample_design: Design) -> None:
        assert Design.model_validate_json(sample_design.model_dump_json()) == sample_design
        assert sample_design.referenced_requirement_ids() == {"FR-001", "FR-002", "NFR-001"}

    @pytest.mark.parametrize("path", ["/etc/passwd", "../evil.py", "app/../../x", "C:\\x.py"])
    def test_manifest_rejects_unsafe_paths(self, path: str) -> None:
        with pytest.raises(ValidationError):
            FileSpec(path=path, purpose="p")

    def test_duplicate_manifest_paths(self, sample_design: Design) -> None:
        data = sample_design.model_dump()
        data["file_manifest"][1]["path"] = "app/main.py"
        with pytest.raises(ValidationError, match="Duplicate manifest paths"):
            Design.model_validate(data)

    def test_dependency_must_be_pinned(self, sample_design: Design) -> None:
        data = sample_design.model_dump()
        data["dependencies"][0]["version"] = ">=0.100"
        with pytest.raises(ValidationError):
            Design.model_validate(data)


class TestCodeBundle:
    def test_create_requires_hash(self) -> None:
        with pytest.raises(ValidationError, match="sha256 is required"):
            FileChange(path="app/main.py", action=FileAction.CREATE)
        FileChange(path="old.py", action=FileAction.DELETE)  # ok without hash

    def test_unique_paths(self) -> None:
        change = FileChange(path="a.py", action=FileAction.CREATE, sha256=SHA)
        with pytest.raises(ValidationError, match="Duplicate file paths"):
            CodeBundle(files=[change, change])


class TestTestReport:
    def _report(self, coverage: float = 85.0) -> TestReport:
        return TestReport(
            coverage_percent=coverage,
            results=[
                TestCaseResult(name="t1", outcome=TestOutcome.PASSED, requirement_ids=["FR-001"]),
                TestCaseResult(
                    name="t2",
                    outcome=TestOutcome.FAILED,
                    trace="AssertionError",
                    classification=FailureClassification.CODE_BUG,
                ),
                TestCaseResult(name="t3", outcome=TestOutcome.SKIPPED),
            ],
        )

    def test_counts(self) -> None:
        report = self._report()
        assert (report.total, report.passed, report.failed) == (3, 1, 1)
        assert report.pass_rate == 0.5
        assert not report.is_green
        assert [f.name for f in report.failures()] == ["t2"]

    def test_roundtrip_with_computed_fields(self) -> None:
        report = self._report()
        dumped = report.model_dump(mode="json")
        assert dumped["total"] == 3
        assert TestReport.model_validate(dumped) == report

    def test_classification_only_on_failures(self) -> None:
        with pytest.raises(ValidationError):
            TestCaseResult(
                name="t",
                outcome=TestOutcome.PASSED,
                classification=FailureClassification.TEST_BUG,
            )

    def test_green(self) -> None:
        report = TestReport(
            coverage_percent=80,
            results=[TestCaseResult(name="t", outcome=TestOutcome.PASSED)],
        )
        assert report.is_green
        assert not report.model_copy(update={"coverage_percent": 79.9}).is_green


class TestSecurityReport:
    def _finding(self, **kw: object) -> SecurityFinding:
        base: dict[str, object] = {
            "id": "B608",
            "title": "SQL injection",
            "severity": Severity.HIGH,
            "source": FindingSource.BANDIT,
            "cwe": "CWE-89",
            "file": "app/db.py",
            "line": 12,
        }
        return SecurityFinding.model_validate(base | kw)

    def test_severity_order(self) -> None:
        assert Severity.CRITICAL.is_blocking
        assert Severity.HIGH.is_blocking
        assert not Severity.MEDIUM.is_blocking

    def test_llm_finding_without_location_needs_review(self) -> None:
        f = self._finding(source=FindingSource.LLM_REVIEW, file=None, line=None)
        assert f.status == FindingStatus.NEEDS_REVIEW
        assert not f.is_blocking

    def test_llm_finding_with_location_blocks(self) -> None:
        assert self._finding(source=FindingSource.LLM_REVIEW).is_blocking

    def test_pass_with_blocking_finding_is_rejected(self) -> None:
        with pytest.raises(ValidationError, match="inconsistent"):
            SecurityReport(findings=[self._finding()], verdict="pass")

    def test_pass_with_resolved_finding(self) -> None:
        report = SecurityReport(
            findings=[self._finding(status=FindingStatus.RESOLVED)],
            verdict="pass",
        )
        assert report.blocking_findings() == []

    def test_blocking_dependency_vuln(self) -> None:
        vuln = DependencyVulnerability(
            package="x",
            installed_version="1.0",
            vuln_id="PYSEC-1",
            severity=Severity.CRITICAL,
        )
        with pytest.raises(ValidationError):
            SecurityReport(dependency_vulnerabilities=[vuln], verdict="pass")

    def test_secrets_block(self) -> None:
        with pytest.raises(ValidationError):
            SecurityReport(secrets_found=1, verdict="pass")


class TestDeploymentPackage:
    def test_smoke_requires_build(self) -> None:
        with pytest.raises(ValidationError):
            DeploymentPackage(files=["Dockerfile"], build_succeeded=False, smoke_test_passed=True)

    def test_ok(self) -> None:
        pkg = DeploymentPackage(
            files=["Dockerfile", ".github/workflows/ci.yml"],
            build_succeeded=True,
            smoke_test_passed=True,
        )
        assert DeploymentPackage.model_validate_json(pkg.model_dump_json()) == pkg


class TestEvaluationReport:
    def test_weighted_score(self) -> None:
        report = EvaluationReport(
            dimensions=[
                DimensionScore(name="tests", weight=20, score=100),
                DimensionScore(name="security", weight=20, score=50),
            ],
            threshold=70,
        )
        assert report.total_score == 75.0
        assert report.passed
        assert report.weakest_dimension().name == "security"
        assert EvaluationReport.model_validate(report.model_dump()) == report
