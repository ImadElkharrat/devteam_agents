"""Deterministic security scans run before the LLM review (§4.5).

* :func:`run_bandit`         — Python SAST (injection, shell, weak crypto...).
* :func:`run_detect_secrets` — hard-coded secrets (keywords, cloud keys...).
* :func:`run_pip_audit`      — known CVEs in the pinned ``requirements.txt``.

Every result is mapped to :class:`SecurityFinding` / :class:`DependencyVulnerability`
with its CWE and OWASP Top 10 (2021) category. Test files are skipped: fake
credentials and ``assert`` are expected there and would only add noise.
"""

import json
import subprocess
import sys
from pathlib import Path

from detect_secrets.core.secrets_collection import SecretsCollection
from detect_secrets.settings import default_settings

from devteam.memory.workspace import Workspace
from devteam.protocol.artifacts import (
    DependencyVulnerability,
    FindingSource,
    FindingStatus,
    SecurityFinding,
    Severity,
)

EXCLUDED_DIRS = ("tests", ".git", ".venv", "venv", "__pycache__")

# OWASP Top 10 (2021) category for the CWEs the scanners and the LLM report most.
CWE_TO_OWASP: dict[int, str] = {
    22: "A01:2021",  # path traversal
    284: "A01:2021",  # improper access control
    285: "A01:2021",
    639: "A01:2021",  # IDOR
    862: "A01:2021",  # missing authorization
    863: "A01:2021",
    200: "A01:2021",  # information exposure
    327: "A02:2021",  # broken crypto
    328: "A02:2021",
    330: "A02:2021",  # weak randomness
    295: "A02:2021",  # certificate validation
    20: "A03:2021",  # input validation
    78: "A03:2021",  # OS command injection
    79: "A03:2021",  # XSS
    89: "A03:2021",  # SQL injection
    94: "A03:2021",  # code injection
    95: "A03:2021",
    400: "A04:2021",  # uncontrolled resource consumption (insecure design)
    770: "A04:2021",
    209: "A04:2021",  # error message information leak
    16: "A05:2021",  # security misconfiguration
    605: "A05:2021",  # binding to all interfaces
    611: "A05:2021",  # XXE
    703: "A05:2021",  # improper exception handling
    1104: "A06:2021",  # vulnerable components
    259: "A07:2021",  # hard-coded password
    287: "A07:2021",  # improper authentication
    306: "A07:2021",  # missing authentication
    307: "A07:2021",  # brute force
    522: "A07:2021",  # insufficiently protected credentials
    798: "A07:2021",  # hard-coded credentials
    502: "A08:2021",  # unsafe deserialization
    345: "A08:2021",
    778: "A09:2021",  # insufficient logging
    918: "A10:2021",  # SSRF
}

# Bandit under-rates some flaws (SQL built from strings is MEDIUM, often with LOW
# confidence; hard-coded passwords are LOW). These checks detect a directly
# exploitable pattern, so their findings are raised to HIGH (blocking). Checks that
# only flag a risky *import* (e.g. B404 ``import subprocess``) are left as rated.
ESCALATED_CHECKS = {
    "B102",  # exec
    "B105",  # hard-coded password (string)
    "B106",  # hard-coded password (argument)
    "B107",  # hard-coded password (default)
    "B301",  # pickle loads
    "B307",  # eval
    "B506",  # yaml.load
    "B602",  # subprocess with shell=True
    "B605",  # os.system / shell
    "B608",  # SQL built from strings
    "B609",  # wildcard injection
}

_BANDIT_SEVERITY = {"LOW": Severity.LOW, "MEDIUM": Severity.MEDIUM, "HIGH": Severity.HIGH}


class ScanError(RuntimeError):
    """A scanner could not run (missing tool, crash, no network...)."""


def owasp_for(cwe: str | int | None) -> str | None:
    if cwe is None:
        return None
    number = int(str(cwe).upper().removeprefix("CWE-"))
    return CWE_TO_OWASP.get(number)


def _scanned_python_files(ws: Workspace) -> list[str]:
    return [
        p
        for p in ws.list_files()
        if p.endswith(".py")
        and not any(part in EXCLUDED_DIRS for part in p.split("/")[:-1])
        and not Path(p).name.startswith("test_")
    ]


def _run(args: list[str], cwd: Path, timeout: float) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(  # noqa: S603 - fixed module invocation, no shell
            [sys.executable, "-m", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ScanError(f"{args[0]} timed out after {timeout}s") from exc


# ---------------------------------------------------------------------------
# bandit
# ---------------------------------------------------------------------------


def run_bandit(ws: Workspace, *, timeout: float = 120) -> list[SecurityFinding]:
    """Static analysis of the generated Python code."""
    files = _scanned_python_files(ws)
    if not files:
        return []
    result = _run(["bandit", "-f", "json", "-q", "--", *files], ws.root, timeout)
    if result.returncode not in (0, 1):  # 1 = issues found
        raise ScanError(f"bandit failed: {result.stderr.strip()[:500]}")
    try:
        report = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise ScanError(f"bandit returned invalid JSON: {result.stdout[:200]}") from exc

    findings: list[SecurityFinding] = []
    for item in report.get("results", []):
        cwe_id = (item.get("issue_cwe") or {}).get("id")
        severity = _BANDIT_SEVERITY.get(item.get("issue_severity", "LOW"), Severity.LOW)
        if item.get("test_id") in ESCALATED_CHECKS and not severity.is_blocking:
            severity = Severity.HIGH
        path = Path(item["filename"]).as_posix().removeprefix("./")
        findings.append(
            SecurityFinding(
                id=f"{item['test_id']}:{path}:{item['line_number']}",
                title=f"{item['test_id']} {item['test_name']}",
                severity=severity,
                source=FindingSource.BANDIT,
                cwe=f"CWE-{cwe_id}" if cwe_id else None,
                owasp=owasp_for(cwe_id),
                file=path,
                line=item["line_number"],
                description=item.get("issue_text", ""),
                remediation=item.get("more_info", ""),
            ),
        )
    return findings


# ---------------------------------------------------------------------------
# detect-secrets
# ---------------------------------------------------------------------------


def run_detect_secrets(ws: Workspace) -> list[SecurityFinding]:
    """Hard-coded secrets in source and config files (tests excluded)."""
    candidates = [
        p
        for p in ws.list_files()
        if not any(part in EXCLUDED_DIRS for part in p.split("/")[:-1])
        and not Path(p).name.startswith("test_")
    ]
    collection = SecretsCollection()
    with default_settings():
        for path in candidates:
            collection.scan_file(str(ws.resolve(path)))

    findings: list[SecurityFinding] = []
    seen: set[tuple[str, int]] = set()
    for filename, secrets in collection.data.items():
        rel = ws.relative(Path(filename))
        for secret in sorted(secrets, key=lambda s: s.line_number):
            key = (rel, secret.line_number)
            if key in seen:  # several detectors can flag the same line
                continue
            seen.add(key)
            findings.append(
                SecurityFinding(
                    id=f"SECRET:{rel}:{secret.line_number}",
                    title=f"Hard-coded secret ({secret.type})",
                    severity=Severity.HIGH,
                    source=FindingSource.DETECT_SECRETS,
                    cwe="CWE-798",
                    owasp=owasp_for(798),
                    file=rel,
                    line=secret.line_number,
                    description=f"{secret.type} detected in source code.",
                    remediation="Read the value from an environment variable and rotate it.",
                ),
            )
    return findings


# ---------------------------------------------------------------------------
# pip-audit
# ---------------------------------------------------------------------------


def run_pip_audit(
    ws: Workspace,
    *,
    requirements: str = "requirements.txt",
    timeout: float = 180,
) -> list[DependencyVulnerability]:
    """Known vulnerabilities of the pinned dependencies (needs network).

    ``--no-deps --disable-pip`` audits exactly the listed pins without installing
    anything. pip-audit gives no severity, so vulnerabilities default to MEDIUM:
    the evaluator weighs them, but they do not block on their own.
    """
    if not ws.exists(requirements):
        return []
    result = _run(
        [
            "pip_audit",
            "-r",
            requirements,
            "--no-deps",
            "--disable-pip",
            "-f",
            "json",
            "--progress-spinner",
            "off",
        ],
        ws.root,
        timeout,
    )
    if result.returncode not in (0, 1):  # 1 = vulnerabilities found
        raise ScanError(f"pip-audit failed: {result.stderr.strip()[-500:]}")
    try:
        report = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise ScanError(f"pip-audit returned invalid JSON: {result.stderr.strip()[-300:]}") from exc

    # pip-audit can list the same advisory several times for one package: keep one.
    vulnerabilities: dict[tuple[str, str], DependencyVulnerability] = {}
    for dep in report.get("dependencies", []):
        for vuln in dep.get("vulns", []):
            vulnerabilities.setdefault(
                (dep["name"].lower(), vuln["id"]),
                DependencyVulnerability(
                    package=dep["name"],
                    installed_version=dep["version"],
                    vuln_id=vuln["id"],
                    severity=Severity.MEDIUM,
                    fixed_versions=vuln.get("fix_versions", []),
                ),
            )
    return list(vulnerabilities.values())


def scan_unavailable(tool: FindingSource, error: Exception) -> SecurityFinding:
    """Non-blocking marker recorded when a scanner could not run."""
    return SecurityFinding(
        id=f"{tool.value.upper()}:UNAVAILABLE",
        title=f"{tool.value} could not run",
        severity=Severity.INFO,
        source=tool,
        description=str(error)[:500],
        remediation="Re-run the security scan when the tool is available.",
        status=FindingStatus.NEEDS_REVIEW,
    )
