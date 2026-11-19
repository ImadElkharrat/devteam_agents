"""Tests for the Security agent: real scanners + recorded (fake) LLM review."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from devteam.agents.base import AgentContext
from devteam.agents.security import SecurityAgent
from devteam.config import LLMConfig, LLMProvider
from devteam.llm.client import FakeLLM, LLMClient
from devteam.memory.store import MemoryStore
from devteam.memory.workspace import Workspace
from devteam.protocol.artifacts import (
    Design,
    FindingScope,
    FindingSource,
    FindingStatus,
    SecurityReport,
)
from devteam.protocol.messages import AgentName
from tests.unit.test_security_scans import LINE_SQL, VULNERABLE_DB

if TYPE_CHECKING:
    from uuid import UUID

FIXTURES = Path(__file__).parent.parent / "fixtures" / "llm_recordings"


def _fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.fixture
def setup(tmp_path: Path) -> tuple[MemoryStore, UUID, Path]:
    store = MemoryStore(tmp_path / "mem.db")
    run_id = store.create_run("Create a student management API")
    store.put_artifact(
        run_id,
        Design.model_validate(_fixture("architect_students_api.json")),
        AgentName.ARCHITECT,
    )
    ws = Workspace(tmp_path / "workspaces", run_id)
    for path, content in _fixture("developer_students_api.json")["files"].items():
        ws.write_file(path, content)
    return store, run_id, tmp_path / "workspaces"


def make_agent(store: MemoryStore, ws_dir: Path, review: dict) -> SecurityAgent:
    client = LLMClient(LLMConfig(provider=LLMProvider.FAKE, max_retries=1))
    client.model = FakeLLM(responses=[review])
    # pip-audit needs the network: covered separately (mocked + live test)
    return SecurityAgent(client, store, ws_dir, audit_dependencies=False)


def _line_of(ws: Workspace, path: str, needle: str) -> int:
    return next(i for i, line in enumerate(ws.read_file(path).splitlines(), 1) if needle in line)


class TestCleanProject:
    def test_reference_app_passes(self, setup: tuple) -> None:
        store, run_id, ws_dir = setup
        review = {"summary": "No exploitable issue.", "findings": []}
        result = make_agent(store, ws_dir, review).run(AgentContext(run_id=run_id))

        report = result.artifact
        assert isinstance(report, SecurityReport)
        assert report.verdict == "pass"
        assert report.blocking_findings() == []
        assert str(result.artifact_ref) == "security_report@v1"
        assert store.latest(run_id, SecurityReport) == report
        decision = store.get_decisions(run_id, agent=AgentName.SECURITY)[0]
        assert decision.summary.startswith("Security verdict: pass")

    def test_medium_llm_finding_does_not_block(self, setup: tuple) -> None:
        store, run_id, ws_dir = setup
        ws = Workspace(ws_dir, run_id)
        line = _line_of(ws, "app/routers/students.py", "def list_students")
        review = {
            "summary": "Hardening only.",
            "findings": [
                {
                    "title": "No rate limiting on list endpoint",
                    "severity": "medium",
                    "cwe": "770",
                    "file": "app/routers/students.py",
                    "line": line,
                    "description": "Unlimited requests.",
                    "remediation": "Add a rate limiter.",
                },
            ],
        }
        report = make_agent(store, ws_dir, review).run(AgentContext(run_id=run_id)).artifact
        assert isinstance(report, SecurityReport)
        assert report.verdict == "pass"
        llm = [f for f in report.findings if f.source == FindingSource.LLM_REVIEW]
        assert llm[0].cwe == "CWE-770"
        assert llm[0].owasp == "A04:2021"  # derived from the CWE
        assert llm[0].status == FindingStatus.OPEN


class TestVulnerableProject:
    """Acceptance (Phase 5): a seeded SQL injection is detected and blocks."""

    def _seed(self, ws_dir: Path, run_id: UUID) -> Workspace:
        ws = Workspace(ws_dir, run_id)
        ws.write_file("app/db.py", VULNERABLE_DB)
        return ws

    def test_seeded_sql_injection_fails_the_audit(self, setup: tuple) -> None:
        store, run_id, ws_dir = setup
        self._seed(ws_dir, run_id)
        review = {"summary": "See scanner results.", "findings": []}
        report = make_agent(store, ws_dir, review).run(AgentContext(run_id=run_id)).artifact

        assert isinstance(report, SecurityReport)
        assert report.verdict == "fail"
        assert report.secrets_found == 1
        sql = [f for f in report.blocking_findings() if f.cwe == "CWE-89"]
        assert [(f.file, f.line, f.owasp) for f in sql] == [("app/db.py", LINE_SQL, "A03:2021")]
        assert all(f.scope == FindingScope.CODE for f in sql)

    def test_llm_duplicate_of_scanner_is_dropped(self, setup: tuple) -> None:
        store, run_id, ws_dir = setup
        self._seed(ws_dir, run_id)
        review = {
            "summary": "SQL injection.",
            "findings": [
                {
                    "title": "SQL injection",
                    "severity": "critical",
                    "cwe": "CWE-89",
                    "file": "app/db.py",
                    "line": LINE_SQL,
                },
            ],
        }
        report = make_agent(store, ws_dir, review).run(AgentContext(run_id=run_id)).artifact
        assert isinstance(report, SecurityReport)
        assert len([f for f in report.findings if f.cwe == "CWE-89"]) == 1

    def test_prompt_contains_numbered_code_and_scanner_results(self, setup: tuple) -> None:
        store, run_id, ws_dir = setup
        self._seed(ws_dir, run_id)
        agent = make_agent(store, ws_dir, {"summary": "", "findings": []})
        built = agent._build_user_prompt(
            AgentContext(run_id=run_id, extra={"scan_summary": "- app/db.py:9 CWE-89"}),
        )
        assert f"{LINE_SQL:4d} |     query = " in built
        assert "Already reported by the scanners" in built
        assert "POST /students (auth_required=True)" in built


class TestLlmFindingVerification:
    def _review(self, **finding: object) -> dict:
        base: dict[str, object] = {
            "title": "Missing authentication on DELETE",
            "severity": "critical",
            "cwe": "CWE-306",
            "owasp": "A01:2021",
            "description": "anyone can delete",
            "remediation": "add require_api_key",
        }
        return {"summary": "", "findings": [base | finding]}

    def test_verified_critical_blocks_with_design_scope(self, setup: tuple) -> None:
        store, run_id, ws_dir = setup
        review = self._review(file="app/routers/students.py", line=3, scope="design")
        report = make_agent(store, ws_dir, review).run(AgentContext(run_id=run_id)).artifact
        assert isinstance(report, SecurityReport)
        assert report.verdict == "fail"
        finding = report.blocking_findings()[0]
        assert finding.scope == FindingScope.DESIGN
        assert finding.id == "LLM-001"

    @pytest.mark.parametrize(
        "location",
        [
            {"file": "app/ghost.py", "line": 3},  # file does not exist
            {"file": "app/auth.py", "line": 9999},  # line out of range
            {"file": "../../etc/passwd", "line": 1},  # outside the workspace
            {},  # no location at all
        ],
    )
    def test_unverifiable_finding_needs_review(self, setup: tuple, location: dict) -> None:
        store, run_id, ws_dir = setup
        report = (
            make_agent(store, ws_dir, self._review(**location))
            .run(AgentContext(run_id=run_id))
            .artifact
        )
        assert isinstance(report, SecurityReport)
        assert report.verdict == "pass"
        llm = [f for f in report.findings if f.source == FindingSource.LLM_REVIEW]
        assert llm[0].status == FindingStatus.NEEDS_REVIEW

    def test_invalid_owasp_replaced_from_cwe(self, setup: tuple) -> None:
        store, run_id, ws_dir = setup
        review = self._review(file="app/auth.py", line=1, owasp="Top-1", severity="low")
        report = make_agent(store, ws_dir, review).run(AgentContext(run_id=run_id)).artifact
        assert isinstance(report, SecurityReport)
        llm = [f for f in report.findings if f.source == FindingSource.LLM_REVIEW]
        assert llm[0].owasp == "A07:2021"  # CWE-306


def test_requires_code(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "m.db")
    run_id = store.create_run("x")
    agent = make_agent(store, tmp_path / "w", {"summary": "", "findings": []})
    with pytest.raises(ValueError, match="No code to audit"):
        agent.run(AgentContext(run_id=run_id))
