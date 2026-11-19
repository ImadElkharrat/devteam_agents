"""Tests for devteam.tools.security_scans — real bandit/detect-secrets on a seeded sample."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import ClassVar

import pytest

from devteam.memory.workspace import Workspace
from devteam.protocol.artifacts import FindingSource, FindingStatus, Severity
from devteam.tools import security_scans
from devteam.tools.security_scans import (
    ScanError,
    owasp_for,
    run_bandit,
    run_detect_secrets,
    run_pip_audit,
    scan_unavailable,
)

FIXTURES = Path(__file__).parent.parent / "fixtures" / "llm_recordings"

# Deliberately vulnerable code (plan §9 Phase 5 acceptance): SQL built by string
# concatenation, a hard-coded password and a shell command.
VULNERABLE_DB = """\
import sqlite3
import subprocess

DB_PASSWORD = "Sup3rS3cr3tPassw0rd!"


def find_student(name):
    conn = sqlite3.connect("students.db")
    query = "SELECT * FROM students WHERE name = '" + name + "'"
    return conn.execute(query).fetchall()


def backup(path):
    return subprocess.call("tar czf backup.tgz " + path, shell=True)
"""

LINE_SQL = 9
LINE_PASSWORD = 4
LINE_SHELL = 14


@pytest.fixture
def vulnerable_ws(tmp_path: Path) -> Workspace:
    ws = Workspace(tmp_path, "vuln", use_git=False)
    ws.write_file("app/__init__.py", "")
    ws.write_file("app/db.py", VULNERABLE_DB)
    # Test files are excluded: fake credentials are normal there.
    ws.write_file("tests/test_db.py", 'PASSWORD = "another-hardcoded-pass-123"\nassert True\n')
    return ws


@pytest.fixture
def clean_ws(tmp_path: Path) -> Workspace:
    ws = Workspace(tmp_path, "clean", use_git=False)
    files = json.loads((FIXTURES / "developer_students_api.json").read_text(encoding="utf-8"))
    for path, content in files["files"].items():
        ws.write_file(path, content)
    return ws


class TestOwaspMapping:
    @pytest.mark.parametrize(
        ("cwe", "expected"),
        [("CWE-89", "A03:2021"), (798, "A07:2021"), ("22", "A01:2021"), ("CWE-99999", None)],
    )
    def test_mapping(self, cwe: str | int, expected: str | None) -> None:
        assert owasp_for(cwe) == expected

    def test_none(self) -> None:
        assert owasp_for(None) is None


class TestBandit:
    def test_detects_sql_injection_as_blocking(self, vulnerable_ws: Workspace) -> None:
        findings = run_bandit(vulnerable_ws)
        sql = [f for f in findings if f.cwe == "CWE-89"]
        assert len(sql) == 1
        assert sql[0].file == "app/db.py"
        assert sql[0].line == LINE_SQL
        assert sql[0].owasp == "A03:2021"
        # bandit rates it MEDIUM; our policy escalates exploitable CWEs to HIGH
        assert sql[0].severity == Severity.HIGH
        assert sql[0].is_blocking

    def test_detects_shell_and_password(self, vulnerable_ws: Workspace) -> None:
        by_line = {f.line: f for f in run_bandit(vulnerable_ws)}
        assert by_line[LINE_SHELL].cwe == "CWE-78"
        assert by_line[LINE_SHELL].is_blocking
        assert by_line[LINE_PASSWORD].cwe == "CWE-259"
        assert by_line[LINE_PASSWORD].severity == Severity.HIGH

    def test_risky_import_alone_does_not_block(self, vulnerable_ws: Workspace) -> None:
        imports = [f for f in run_bandit(vulnerable_ws) if f.title.startswith("B404")]
        assert imports
        assert not any(f.is_blocking for f in imports)

    def test_tests_are_not_scanned(self, vulnerable_ws: Workspace) -> None:
        assert all(not f.file.startswith("tests/") for f in run_bandit(vulnerable_ws))  # type: ignore[union-attr]

    def test_reference_app_has_no_blocking_issue(self, clean_ws: Workspace) -> None:
        assert [f for f in run_bandit(clean_ws) if f.is_blocking] == []

    def test_empty_workspace(self, tmp_path: Path) -> None:
        assert run_bandit(Workspace(tmp_path, "empty", use_git=False)) == []

    def test_tool_failure(self, vulnerable_ws: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
        def broken(*_a: object, **_k: object) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess([], 2, stdout="", stderr="boom")

        monkeypatch.setattr(security_scans, "_run", broken)
        with pytest.raises(ScanError, match="bandit failed"):
            run_bandit(vulnerable_ws)


class TestDetectSecrets:
    def test_finds_hardcoded_password(self, vulnerable_ws: Workspace) -> None:
        findings = run_detect_secrets(vulnerable_ws)
        assert [(f.file, f.line) for f in findings] == [("app/db.py", LINE_PASSWORD)]
        assert findings[0].cwe == "CWE-798"
        assert findings[0].source == FindingSource.DETECT_SECRETS
        assert findings[0].is_blocking

    def test_reference_app_is_clean(self, clean_ws: Workspace) -> None:
        assert run_detect_secrets(clean_ws) == []


class TestPipAudit:
    REPORT: ClassVar[dict] = {
        "dependencies": [
            {"name": "fastapi", "version": "0.115.0", "vulns": []},
            {
                "name": "jinja2",
                "version": "2.10",
                "vulns": [{"id": "PYSEC-2019-217", "fix_versions": ["2.10.1"]}],
            },
        ],
    }

    def _fake(self, code: int, stdout: str) -> object:
        def fake_run(
            args: list[str], cwd: Path, timeout: float
        ) -> subprocess.CompletedProcess[str]:
            assert args[0] == "pip_audit"
            assert "--no-deps" in args
            return subprocess.CompletedProcess(args, code, stdout=stdout, stderr="warning")

        return fake_run

    def test_parses_vulnerabilities(
        self,
        clean_ws: Workspace,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        clean_ws.write_file("requirements.txt", "fastapi==0.115.0\njinja2==2.10\n")
        monkeypatch.setattr(security_scans, "_run", self._fake(1, json.dumps(self.REPORT)))
        vulns = run_pip_audit(clean_ws)
        assert [(v.package, v.vuln_id, v.fixed_versions) for v in vulns] == [
            ("jinja2", "PYSEC-2019-217", ["2.10.1"]),
        ]
        assert not vulns[0].severity.is_blocking

    def test_duplicate_advisories_are_merged(
        self,
        clean_ws: Workspace,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Seen on a real run: pip-audit listed PYSEC-2026-2270 twice for python-dotenv.
        clean_ws.write_file("requirements.txt", "python-dotenv==1.0.1\n")
        vuln = {"id": "PYSEC-2026-2270", "fix_versions": ["1.2.2"]}
        dep = {"name": "python-dotenv", "version": "1.0.1", "vulns": [vuln, vuln]}
        report = {"dependencies": [dep]}
        monkeypatch.setattr(security_scans, "_run", self._fake(1, json.dumps(report)))
        assert [v.vuln_id for v in run_pip_audit(clean_ws)] == ["PYSEC-2026-2270"]

    def test_no_requirements(self, tmp_path: Path) -> None:
        assert run_pip_audit(Workspace(tmp_path, "none", use_git=False)) == []

    def test_offline_raises_scan_error(
        self,
        clean_ws: Workspace,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        clean_ws.write_file("requirements.txt", "fastapi==0.115.0\n")
        monkeypatch.setattr(security_scans, "_run", self._fake(1, "not json"))
        with pytest.raises(ScanError, match="invalid JSON"):
            run_pip_audit(clean_ws)

    @pytest.mark.live
    def test_live_known_cve(self, clean_ws: Workspace) -> None:
        clean_ws.write_file("requirements.txt", "jinja2==2.10\n")
        assert any(v.package == "jinja2" for v in run_pip_audit(clean_ws))


def test_scan_unavailable_is_not_blocking() -> None:
    marker = scan_unavailable(FindingSource.PIP_AUDIT, ScanError("no network"))
    assert marker.status == FindingStatus.NEEDS_REVIEW
    assert not marker.is_blocking
