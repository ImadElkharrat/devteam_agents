"""Tester agent: generates and runs tests, classifies failures (§4.4, Phase 4).

The Tester derives tests from the **specification's acceptance criteria**
(Given/When/Then), not from reading the code — this avoids tests that merely
mirror bugs.  Tests are executed in a Docker sandbox (see
:mod:`devteam.tools.sandbox`).

Failure classification:

* **code_bug**  — the application code is wrong → sent to Developer
* **test_bug**  — the test itself is flawed → Tester fixes it internally
* **spec_gap**  — the spec does not cover this behaviour → sent to Analyst
"""

from __future__ import annotations

import json
import logging
import re
from typing import TYPE_CHECKING, Any, ClassVar

from pydantic import BaseModel, ConfigDict, Field

from devteam.agents.base import PROMPTS_DIR, AgentContext, AgentResult, BaseAgent
from devteam.memory.workspace import Workspace
from devteam.protocol.artifacts import (
    Artifact,
    CodeBundle,
    Design,
    FailureClassification,
    Specification,
    TestCaseResult,
    TestOutcome,
    TestReport,
)
from devteam.protocol.messages import AgentName, Decision, DecisionCategory
from devteam.tools.sandbox import (
    PytestResult,
    SandboxConfig,
    run_tests_in_sandbox,
)

if TYPE_CHECKING:
    from pathlib import Path
    from uuid import UUID

    from devteam.llm.client import LLMClient
    from devteam.memory.store import MemoryStore

logger = logging.getLogger(__name__)

# Maximum attempts the Tester makes to fix its own test bugs before giving up
_MAX_TEST_FIX_ATTEMPTS = 2

# Regex to extract requirement IDs like fr001, FR-001, nfr003 from test names
_REQ_ID_RE = re.compile(r"(?:fr|nfr)[\-_]?(\d{3})", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Internal LLM output schemas (not inter-agent artifacts)
# ---------------------------------------------------------------------------


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GeneratedTestFile(_Strict):
    """One generated test source file."""

    __test__ = False

    path: str = Field(min_length=1)
    content: str


class GeneratedTestSuite(_Strict):
    """LLM answer: a complete test suite for the generated project."""

    __test__ = False

    files: list[GeneratedTestFile] = Field(min_length=1)
    notes: str = ""


class FailureAnalysis(_Strict):
    """LLM classification of a single test failure."""

    test_name: str = Field(min_length=1)
    classification: FailureClassification
    reasoning: str = ""


class FailureClassifications(_Strict):
    """LLM answer: classification of every failure in a test run."""

    analyses: list[FailureAnalysis] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def extract_requirement_ids(test_name: str) -> list[str]:
    """Extract requirement IDs from a test function name.

    ``test_fr001_create_student`` → ``["FR-001"]``
    ``test_nfr003_rate_limit``    → ``["NFR-003"]``
    """
    ids: list[str] = []
    for match in _REQ_ID_RE.finditer(test_name):
        num = match.group(1)
        # Determine prefix from the matched text
        prefix_text = test_name[match.start() : match.start() + 3].upper()
        if prefix_text.startswith("NFR"):
            ids.append(f"NFR-{num}")
        else:
            ids.append(f"FR-{num}")
    return ids


def _compact_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=1)


def _pytest_to_test_outcome(outcome: str) -> TestOutcome:
    """Map a pytest outcome string to our enum."""
    mapping = {
        "passed": TestOutcome.PASSED,
        "failed": TestOutcome.FAILED,
        "error": TestOutcome.ERROR,
        "skipped": TestOutcome.SKIPPED,
    }
    return mapping.get(outcome.lower(), TestOutcome.ERROR)


# ---------------------------------------------------------------------------
# Agent
# ---------------------------------------------------------------------------


class TesterAgent(BaseAgent):
    """Specialist that generates spec-driven tests and runs them in a sandbox."""

    __test__ = False

    name: ClassVar[AgentName] = AgentName.TESTER
    output_schema: ClassVar[type[Artifact]] = TestReport

    def __init__(
        self,
        llm: LLMClient,
        memory: MemoryStore,
        workspaces_dir: Path | str,
        *,
        sandbox_config: SandboxConfig | None = None,
    ) -> None:
        super().__init__(llm, memory)
        self.workspaces_dir = __import__("pathlib").Path(workspaces_dir)
        self.sandbox_config = sandbox_config or SandboxConfig()
        self._classify_prompt = (PROMPTS_DIR / "tester_system.md").read_text(encoding="utf-8")

    # ---- context helpers --------------------------------------------------

    def _load_inputs(
        self,
        run_id: UUID,
    ) -> tuple[Specification, Design, CodeBundle | None]:
        spec = self.memory.latest(run_id, Specification)
        if spec is None:
            raise ValueError(f"No Specification found for run {run_id}")
        design = self.memory.latest(run_id, Design)
        if design is None:
            raise ValueError(f"No Design found for run {run_id}")
        code_bundle = self.memory.latest(run_id, CodeBundle)
        return spec, design, code_bundle

    def _build_user_prompt(self, ctx: AgentContext) -> str:
        """Build the test-generation prompt from spec + design + entrypoint."""
        spec, design, code_bundle = self._load_inputs(ctx.run_id)

        entrypoint = code_bundle.entrypoint if code_bundle else "app.main:app"

        # Acceptance criteria, one per requirement
        criteria_parts: list[str] = []
        for req in spec.functional_requirements:
            criteria_parts.append(f"### {req.id}: {req.title}")
            criteria_parts.append(f"{req.description}")
            criteria_parts.extend(
                f"- **Given** {ac.given} **When** {ac.when} **Then** {ac.then}"
                for ac in req.acceptance_criteria
            )
            criteria_parts.append("")

        # API contract
        endpoints: list[dict[str, Any]] = [
            {
                "method": ep.method,
                "path": ep.path,
                "summary": ep.summary,
                "status_codes": ep.status_codes,
                "auth_required": ep.auth_required,
            }
            for ep in design.api_contract
        ]

        # Data model
        entities = [
            {"name": e.name, "fields": [f.model_dump() for f in e.fields]}
            for e in spec.entities
        ]

        nfr_lines = [
            f"- **{r.id}** ({r.category}): {r.description}"
            for r in spec.non_functional_requirements
        ]

        sections = [
            "## Application entrypoint",
            f"`{entrypoint}`",
            "",
            "## Functional requirements and acceptance criteria",
            *criteria_parts,
            "## Non-functional requirements",
            *nfr_lines,
            "",
            "## API contract",
            f"```json\n{_compact_json(endpoints)}\n```",
            "",
            "## Data entities",
            f"```json\n{_compact_json(entities)}\n```",
        ]

        if ctx.feedback:
            sections += [
                "",
                "## Feedback from previous run",
                ctx.feedback,
            ]

        return "\n".join(sections)

    # ---- classification prompt ---------------------------------------------

    def _build_classify_prompt(
        self,
        failures: list[dict[str, str]],
        spec: Specification,
    ) -> str:
        """Build a prompt asking the LLM to classify each failure."""
        criteria: list[str] = []
        for req in spec.functional_requirements:
            criteria.extend(
                f"- {req.id}: Given {ac.given}, When {ac.when}, Then {ac.then}"
                for ac in req.acceptance_criteria
            )

        instructions = (
            "Classify each test failure as one of:\n"
            "- **code_bug**: the application code does not match the spec\n"
            "- **test_bug**: the test itself is wrong (bad setup, bad assertion)\n"
            "- **spec_gap**: the specification is ambiguous or missing a requirement\n\n"
            "## Acceptance criteria\n"
        )
        return (
            instructions
            + "\n".join(criteria)
            + "\n\n## Failures\n"
            + "\n".join(
                f"### {f['test_name']}\n```\n{f['trace']}\n```" for f in failures
            )
        )

    # ---- main entry point --------------------------------------------------

    def run(self, ctx: AgentContext) -> AgentResult:
        """Generate tests → run in sandbox → classify failures → return report."""
        spec, _design, _code_bundle = self._load_inputs(ctx.run_id)
        ws = Workspace(self.workspaces_dir, ctx.run_id)

        # --- Step 1: generate test files via LLM ----------------------------
        test_suite = self._generate_tests(ctx, ws)

        # --- Step 2+3: run → classify → optionally fix test bugs → re-run ---
        pytest_result, classifications = self._run_and_classify(
            ws, spec, test_suite,
        )

        # --- Step 4: build TestReport artifact ------------------------------
        report = self._build_report(pytest_result, classifications)

        # --- Step 5: commit, store, return ----------------------------------
        ws.commit(f"tester: generated {len(test_suite.files)} test files")
        ref = self.memory.put_artifact(ctx.run_id, report, self.name)

        summary = (
            f"Tests: {report.passed}/{report.total} passed, "
            f"coverage {report.coverage_percent:.0f}%"
        )
        self.memory.log_decision(
            Decision(
                run_id=ctx.run_id,
                agent=self.name,
                category=DecisionCategory.OTHER,
                summary=summary,
                artifact_refs=[str(ref)],
            ),
        )
        logger.info("Tester stored %s (%s)", ref, summary)
        return AgentResult(artifact=report, artifact_ref=ref, decisions=[summary])

    # ---- step 1: generate tests -------------------------------------------

    def _generate_tests(
        self,
        ctx: AgentContext,
        ws: Workspace,
    ) -> GeneratedTestSuite:
        """Ask the LLM to produce test files, write them into the workspace."""
        prompt = self._build_user_prompt(ctx)
        test_suite = self.llm.generate_structured(
            prompt,
            GeneratedTestSuite,
            system=self._system_prompt,
        )

        for test_file in test_suite.files:
            ws.write_file(test_file.path, test_file.content)
            logger.debug("Wrote test file: %s", test_file.path)

        return test_suite

    # ---- step 2+3: run + classify + retry test bugs -----------------------

    def _run_and_classify(
        self,
        ws: Workspace,
        spec: Specification,
        test_suite: GeneratedTestSuite,
    ) -> tuple[PytestResult, dict[str, FailureClassification]]:
        """Execute tests and classify failures, retrying test bugs."""
        classifications: dict[str, FailureClassification] = {}

        for attempt in range(_MAX_TEST_FIX_ATTEMPTS + 1):
            test_paths = [f.path for f in test_suite.files if f.path.endswith(".py")]
            pytest_result = run_tests_in_sandbox(
                ws.root,
                self.sandbox_config,
                test_paths=test_paths,
            )

            if pytest_result.timed_out:
                logger.warning("Test run timed out (attempt %d)", attempt + 1)
                break

            # Collect failures
            failures = [
                tc for tc in pytest_result.test_cases if tc.outcome == "failed"
            ]
            if not failures:
                break  # all green

            # Classify failures
            classifications = self._classify_failures(failures, spec)

            # Count test bugs
            test_bugs = [
                name
                for name, cls in classifications.items()
                if cls == FailureClassification.TEST_BUG
            ]
            if not test_bugs or attempt == _MAX_TEST_FIX_ATTEMPTS:
                break  # no test bugs or exhausted retries

            # Fix test bugs by regenerating with feedback
            logger.info(
                "Fixing %d test bug(s) (attempt %d/%d)",
                len(test_bugs),
                attempt + 1,
                _MAX_TEST_FIX_ATTEMPTS,
            )
            feedback_items = []
            for tc in failures:
                cls = classifications.get(tc.nodeid)
                if cls == FailureClassification.TEST_BUG:
                    feedback_items.append(
                        f"- {tc.nodeid}: {tc.longrepr or 'failed'} → test bug, fix the test"
                    )

            # Re-generate tests with feedback
            feedback_ctx = AgentContext(
                run_id=ws.run_id,  # type: ignore[arg-type]
                feedback="These tests have bugs, fix them:\n" + "\n".join(feedback_items),
            )
            test_suite = self._generate_tests(feedback_ctx, ws)

        return pytest_result, classifications

    # ---- classification ---------------------------------------------------

    def _classify_failures(
        self,
        failures: list[Any],
        spec: Specification,
    ) -> dict[str, FailureClassification]:
        """Ask the LLM to classify each failure."""
        if not failures:
            return {}

        failure_data = [
            {
                "test_name": tc.nodeid,
                "trace": tc.longrepr or "(no trace)",
            }
            for tc in failures
        ]

        prompt = self._build_classify_prompt(failure_data, spec)
        result = self.llm.generate_structured(
            prompt,
            FailureClassifications,
            system=(
                "You are a test failure analyst. Classify each failure as "
                "code_bug, test_bug, or spec_gap. Respond with valid JSON."
            ),
        )

        return {a.test_name: a.classification for a in result.analyses}

    # ---- report builder ---------------------------------------------------

    def _build_report(
        self,
        pytest_result: PytestResult,
        classifications: dict[str, FailureClassification],
    ) -> TestReport:
        """Convert sandbox results + classifications into a ``TestReport``."""
        results: list[TestCaseResult] = []
        for tc in pytest_result.test_cases:
            outcome = _pytest_to_test_outcome(tc.outcome)
            is_failure = outcome in {TestOutcome.FAILED, TestOutcome.ERROR}
            classification = classifications.get(tc.nodeid) if is_failure else None

            # Extract requirement IDs from the test name
            # e.g. test_fr001_create_student → FR-001
            req_ids = extract_requirement_ids(tc.nodeid)

            results.append(
                TestCaseResult(
                    name=tc.nodeid,
                    outcome=outcome,
                    duration_seconds=tc.duration_seconds,
                    trace=tc.longrepr if is_failure else None,
                    classification=classification,
                    requirement_ids=req_ids,
                ),
            )

        raw_parts = []
        if pytest_result.timed_out:
            raw_parts.append("⚠ Test execution timed out.")
        raw_parts.append(
            f"{pytest_result.passed} passed, {pytest_result.failed} failed, "
            f"{pytest_result.skipped} skipped. Coverage: {pytest_result.coverage_percent:.0f}%"
        )
        raw_summary = " ".join(raw_parts)

        return TestReport(
            results=results,
            coverage_percent=pytest_result.coverage_percent,
            raw_summary=raw_summary,
        )
