"""Security agent: audits code, config and dependencies (§4.5).

1. **Deterministic scans** — bandit (SAST), detect-secrets, pip-audit (CVEs).
2. **LLM review** — logic flaws scanners miss (broken access control, missing
   authentication, weak password handling, verbose errors...), mapped to the
   OWASP Top 10. The model sees the code with line numbers and the scan results.
3. **Verification** — an LLM finding must cite an existing file and line;
   otherwise it is kept as ``needs_review`` (reported, never blocking).

Verdict: ``fail`` if any open HIGH/CRITICAL finding, blocking dependency CVE or
hard-coded secret remains, ``pass`` otherwise. Each finding carries a ``scope``
(``code`` → Developer, ``design`` → Architect) for the orchestrator's routing.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from devteam.agents.base import AgentContext, AgentResult, BaseAgent
from devteam.memory.workspace import PathTraversalError, Workspace
from devteam.protocol.artifacts import (
    Artifact,
    DependencyVulnerability,
    Design,
    FindingScope,
    FindingSource,
    FindingStatus,
    SecurityFinding,
    SecurityReport,
    Severity,
    Specification,
)
from devteam.protocol.messages import AgentName, Decision, DecisionCategory
from devteam.tools.security_scans import (
    EXCLUDED_DIRS,
    ScanError,
    owasp_for,
    run_bandit,
    run_detect_secrets,
    run_pip_audit,
    scan_unavailable,
)

if TYPE_CHECKING:
    from devteam.llm.client import LLMClient
    from devteam.memory.store import MemoryStore

logger = logging.getLogger(__name__)

OWASP_RE = re.compile(r"^(A(0[1-9]|10):2021|API([1-9]|10):2023)$")
DEFAULT_MAX_CODE_CHARS = 60_000


# ---------------------------------------------------------------------------
# LLM output schema (internal)
# ---------------------------------------------------------------------------


class ReviewedFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1)
    severity: Severity
    cwe: str | None = None
    owasp: str | None = None
    file: str | None = None
    line: int | None = Field(default=None, ge=1)
    description: str = ""
    remediation: str = ""
    scope: FindingScope = FindingScope.CODE

    @field_validator("cwe", mode="before")
    @classmethod
    def _normalize_cwe(cls, value: object) -> str | None:
        if value in (None, ""):
            return None
        number = str(value).strip().upper().removeprefix("CWE-")
        return f"CWE-{int(number)}" if number.isdigit() else None


class SecurityReview(BaseModel):
    """LLM answer: logic-level findings the scanners cannot see."""

    model_config = ConfigDict(extra="forbid")

    summary: str = ""
    findings: list[ReviewedFinding] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Agent
# ---------------------------------------------------------------------------


class SecurityAgent(BaseAgent):
    """Specialist that produces a :class:`SecurityReport` for the run workspace."""

    name: ClassVar[AgentName] = AgentName.SECURITY
    output_schema: ClassVar[type[Artifact]] = SecurityReport

    def __init__(
        self,
        llm: LLMClient,
        memory: MemoryStore,
        workspaces_dir: Path | str,
        *,
        audit_dependencies: bool = True,
        max_code_chars: int = DEFAULT_MAX_CODE_CHARS,
    ) -> None:
        super().__init__(llm, memory)
        self.workspaces_dir = Path(workspaces_dir)
        self.audit_dependencies = audit_dependencies
        self.max_code_chars = max_code_chars

    # ---- scans --------------------------------------------------------------

    def _deterministic_scans(
        self,
        ws: Workspace,
    ) -> tuple[list[SecurityFinding], list[DependencyVulnerability]]:
        findings: list[SecurityFinding] = []
        try:
            findings += run_bandit(ws)
        except ScanError as exc:
            findings.append(scan_unavailable(FindingSource.BANDIT, exc))
        findings += run_detect_secrets(ws)

        vulnerabilities: list[DependencyVulnerability] = []
        if self.audit_dependencies:
            try:
                vulnerabilities = run_pip_audit(ws)
            except ScanError as exc:
                findings.append(scan_unavailable(FindingSource.PIP_AUDIT, exc))
        return findings, vulnerabilities

    # ---- prompt ---------------------------------------------------------------

    def _code_listing(self, ws: Workspace) -> str:
        """Source files with line numbers so the model can cite exact lines."""
        blocks: list[str] = []
        used = 0
        for path in ws.list_files():
            parts = path.split("/")
            if any(p in EXCLUDED_DIRS for p in parts[:-1]) or parts[-1].startswith("test_"):
                continue
            if not path.endswith((".py", ".toml", ".cfg", ".ini", ".yml", ".yaml")) and parts[
                -1
            ] not in {"Dockerfile", "requirements.txt"}:
                continue
            numbered = "\n".join(
                f"{i:4d} | {line}" for i, line in enumerate(ws.read_file(path).splitlines(), 1)
            )
            block = f"### {path}\n```\n{numbered}\n```"
            if used + len(block) > self.max_code_chars:
                blocks.append(f"(listing truncated at {self.max_code_chars} characters)")
                break
            blocks.append(block)
            used += len(block)
        return "\n".join(blocks)

    def _build_user_prompt(self, ctx: AgentContext) -> str:
        ws = Workspace(self.workspaces_dir, ctx.run_id)
        design = self.memory.latest(ctx.run_id, Design)
        spec = self.memory.latest(ctx.run_id, Specification)
        parts: list[str] = []
        if design is not None:
            endpoints = [
                f"{e.method} {e.path} (auth_required={e.auth_required})"
                for e in design.api_contract
            ]
            controls = [f"{c.threat} -> {c.control}" for c in design.security_controls]
            parts += [
                "## API contract",
                "\n".join(f"- {e}" for e in endpoints) or "(none)",
                "## Security controls promised by the design",
                "\n".join(f"- {c}" for c in controls) or "(none)",
            ]
        if spec is not None and spec.non_functional_requirements:
            parts += [
                "## Non-functional requirements",
                "\n".join(
                    f"- {r.id} [{r.category}] {r.description}"
                    for r in spec.non_functional_requirements
                ),
            ]
        scans = ctx.extra.get("scan_summary")
        if scans:
            parts += ["## Already reported by the scanners (do not repeat)", str(scans)]
        if ctx.feedback:
            parts += ["## Feedback", ctx.feedback]
        parts += ["## Code (with line numbers)", self._code_listing(ws)]
        return "\n\n".join(parts)

    # ---- verification -----------------------------------------------------------

    @staticmethod
    def _verify(ws: Workspace, index: int, item: ReviewedFinding) -> SecurityFinding:
        """Turn an LLM finding into a SecurityFinding; unverifiable → needs_review."""
        status = FindingStatus.OPEN
        file = item.file.replace("\\", "/").removeprefix("./") if item.file else None
        if file is None or item.line is None:
            status = FindingStatus.NEEDS_REVIEW
        else:
            try:
                exists = ws.exists(file)
            except PathTraversalError:
                exists = False
            if not exists or item.line > len(ws.read_file(file).splitlines()):
                status = FindingStatus.NEEDS_REVIEW
        owasp = item.owasp if item.owasp and OWASP_RE.match(item.owasp) else owasp_for(item.cwe)
        return SecurityFinding(
            id=f"LLM-{index:03d}",
            title=item.title,
            severity=item.severity,
            source=FindingSource.LLM_REVIEW,
            cwe=item.cwe,
            owasp=owasp,
            file=file,
            line=item.line,
            description=item.description,
            remediation=item.remediation,
            status=status,
            scope=item.scope,
        )

    @staticmethod
    def _is_duplicate(candidate: SecurityFinding, existing: list[SecurityFinding]) -> bool:
        return any(
            f.file == candidate.file
            and f.line == candidate.line
            and f.cwe is not None
            and f.cwe == candidate.cwe
            for f in existing
        )

    # ---- entry point --------------------------------------------------------------

    def run(self, ctx: AgentContext) -> AgentResult:
        ws = Workspace(self.workspaces_dir, ctx.run_id)
        if not any(p.endswith(".py") for p in ws.list_files()):
            raise ValueError(f"No code to audit in workspace of run {ctx.run_id}")

        findings, vulnerabilities = self._deterministic_scans(ws)
        summary = "\n".join(
            f"- {f.file}:{f.line} {f.cwe or ''} {f.title}" for f in findings if f.file
        )
        review_ctx = ctx.model_copy(update={"extra": {**ctx.extra, "scan_summary": summary}})
        review = self.llm.generate_structured(
            self._build_user_prompt(review_ctx),
            SecurityReview,
            system=self._system_prompt,
        )
        for index, item in enumerate(review.findings, start=1):
            finding = self._verify(ws, index, item)
            if not self._is_duplicate(finding, findings):
                findings.append(finding)

        secrets_found = sum(
            1
            for f in findings
            if f.source == FindingSource.DETECT_SECRETS and f.status == FindingStatus.OPEN
        )
        blocking = [f for f in findings if f.is_blocking]
        blocking_deps = [v for v in vulnerabilities if v.severity.is_blocking]
        verdict: Literal["pass", "fail"] = (
            "fail" if blocking or blocking_deps or secrets_found else "pass"
        )
        report = SecurityReport(
            findings=findings,
            dependency_vulnerabilities=vulnerabilities,
            secrets_found=secrets_found,
            verdict=verdict,
        )

        ref = self.memory.put_artifact(ctx.run_id, report, self.name)
        decision_summary = (
            f"Security verdict: {verdict} ({len(blocking)} blocking finding(s), "
            f"{len(findings)} total, {len(vulnerabilities)} dependency vulnerability(ies))"
        )
        self.memory.log_decision(
            Decision(
                run_id=ctx.run_id,
                agent=self.name,
                category=DecisionCategory.OTHER,
                summary=decision_summary,
                rationale=review.summary,
                artifact_refs=[str(ref)],
            ),
        )
        logger.info("Security stored %s: %s", ref, decision_summary)
        return AgentResult(artifact=report, artifact_ref=ref, decisions=[decision_summary])
