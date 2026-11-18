"""Static checks run by the Developer after each batch of generated files (§4.3).

Two layers, both offline and without installing the generated project:

* :func:`run_ruff` — syntax errors and undefined names (ruff ``E9``/``F`` rules).
* :func:`check_imports` — every import must resolve:
    - local imports (``from app.models.student import Student``) must point to a
      file of the workspace *and* to a name defined in it;
    - third-party imports must be covered by a dependency declared in the Design.
"""

import ast
import json
import re
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path

from pydantic import BaseModel

from devteam.memory.workspace import Workspace

# Ruff rules that mean "this code cannot run": syntax errors, undefined names,
# misuse of comparisons/returns. Style rules are deliberately left out.
RUFF_RULES = "E9,F63,F7,F82"

# Distribution name -> import names it provides (only where they differ, plus
# the modules a package reliably pulls in transitively).
PACKAGE_IMPORTS: dict[str, set[str]] = {
    "fastapi": {"fastapi", "starlette", "pydantic", "typing_extensions", "anyio"},
    "uvicorn": {"uvicorn"},
    "pydantic": {"pydantic", "pydantic_core", "typing_extensions"},
    "pydantic-settings": {"pydantic_settings"},
    "python-dotenv": {"dotenv"},
    "email-validator": {"email_validator"},
    "pyjwt": {"jwt"},
    "python-jose": {"jose"},
    "python-multipart": {"multipart", "python_multipart"},
    "pyyaml": {"yaml"},
    "psycopg2-binary": {"psycopg2"},
    "psycopg-binary": {"psycopg"},
    "beautifulsoup4": {"bs4"},
    "pillow": {"PIL"},
    "scikit-learn": {"sklearn"},
    "httpx": {"httpx"},
    "passlib": {"passlib"},
    "bcrypt": {"bcrypt"},
    "sqlalchemy": {"sqlalchemy"},
    "alembic": {"alembic", "sqlalchemy"},
    "slowapi": {"slowapi", "limits"},
}


class CheckIssue(BaseModel):
    """One problem found in a generated file."""

    path: str
    line: int | None = None
    code: str
    message: str

    def __str__(self) -> str:
        where = f"{self.path}:{self.line}" if self.line else self.path
        return f"{where} [{self.code}] {self.message}"


def provided_imports(dependencies: Iterable[str]) -> set[str]:
    """Top-level import names made available by the declared distributions."""
    names: set[str] = set()
    for dist in dependencies:
        key = dist.lower().replace("_", "-")
        names |= PACKAGE_IMPORTS.get(key, {re.sub(r"[-.]", "_", key)})
    return names


# ---------------------------------------------------------------------------
# ruff
# ---------------------------------------------------------------------------


def run_ruff(ws: Workspace, paths: Iterable[str]) -> list[CheckIssue]:
    """Run ruff on the given Python files of the workspace."""
    files = [p for p in paths if p.endswith(".py")]
    if not files:
        return []
    for p in files:
        ws.resolve(p)  # path-safety check before handing paths to a subprocess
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
            RUFF_RULES,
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
    if result.returncode not in (0, 1):  # 1 = violations found
        raise RuntimeError(f"ruff failed: {result.stderr.strip()}")
    issues: list[CheckIssue] = []
    for item in json.loads(result.stdout or "[]"):
        path = Path(item["filename"]).resolve().relative_to(ws.root).as_posix()
        issues.append(
            CheckIssue(
                path=path,
                line=(item.get("location") or {}).get("row"),
                code=item.get("code") or "E999",
                message=item["message"],
            ),
        )
    return issues


# ---------------------------------------------------------------------------
# Import resolution
# ---------------------------------------------------------------------------


def _module_path(module: str) -> tuple[str, str]:
    """``app.models.student`` -> (``app/models/student.py``, ``app/models/student/__init__.py``)."""
    base = module.replace(".", "/")
    return f"{base}.py", f"{base}/__init__.py"


def _top_level_names(tree: ast.Module) -> set[str]:
    """Names a module defines at top level (what ``from module import X`` can import)."""
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                names |= {n.id for n in ast.walk(target) if isinstance(n, ast.Name)}
        elif isinstance(node, ast.AnnAssign | ast.AugAssign) and isinstance(
            node.target,
            ast.Name,
        ):
            names.add(node.target.id)
        elif isinstance(node, ast.Import | ast.ImportFrom):
            for alias in node.names:
                names.add((alias.asname or alias.name).split(".")[0])
        elif isinstance(node, ast.If | ast.Try):  # e.g. TYPE_CHECKING or try/except imports
            names |= _top_level_names(ast.Module(body=node.body, type_ignores=[]))
    return names


class _ImportChecker:
    def __init__(
        self,
        ws: Workspace,
        dependencies: Iterable[str],
        planned: Iterable[str],
    ) -> None:
        self.ws = ws
        self.third_party = provided_imports(dependencies)
        self.files = set(ws.list_files())
        self.planned = set(planned) - self.files  # manifest files not written yet
        self.local_roots = {p.split("/")[0].removesuffix(".py") for p in self.files | self.planned}
        self._names_cache: dict[str, set[str] | None] = {}

    def _names_of(self, path: str) -> set[str] | None:
        if path not in self._names_cache:
            try:
                tree = ast.parse(self.ws.read_file(path))
            except SyntaxError:
                self._names_cache[path] = None  # reported by ruff
            else:
                self._names_cache[path] = _top_level_names(tree)
        return self._names_cache[path]

    def _resolve_local(self, module: str) -> tuple[str | None, bool]:
        """Return (existing file, is_planned) for a local module."""
        for candidate in _module_path(module):
            if candidate in self.files:
                return candidate, False
            if candidate in self.planned:
                return None, True
        return None, False

    def check_file(self, path: str) -> list[CheckIssue]:
        try:
            tree = ast.parse(self.ws.read_file(path))
        except SyntaxError:
            return []  # ruff reports syntax errors
        package = path.rsplit("/", 1)[0].replace("/", ".") if "/" in path else ""
        issues: list[CheckIssue] = []

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    issues += self._check_module(path, node.lineno, alias.name)
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if node.level:  # relative import -> absolute
                    parts = package.split(".") if package else []
                    base = parts[: len(parts) - (node.level - 1)] if node.level > 1 else parts
                    module = ".".join([*base, module] if module else base)
                issues += self._check_from(path, node.lineno, module, node.names)
        return issues

    def _check_module(self, path: str, line: int, module: str) -> list[CheckIssue]:
        root = module.split(".", maxsplit=1)[0]
        if root in sys.stdlib_module_names or root == "__future__":
            return []
        if root in self.local_roots:
            found, planned = self._resolve_local(module)
            if found or planned:
                return []
            return [
                CheckIssue(path=path, line=line, code="IMP001", message=f"No module '{module}'")
            ]
        if root in self.third_party:
            return []
        return [
            CheckIssue(
                path=path,
                line=line,
                code="DEP001",
                message=f"'{root}' is imported but not declared in the design dependencies",
            ),
        ]

    def _check_from(
        self,
        path: str,
        line: int,
        module: str,
        names: list[ast.alias],
    ) -> list[CheckIssue]:
        issues = self._check_module(path, line, module)
        if issues or module.split(".", maxsplit=1)[0] not in self.local_roots:
            return issues
        found, _planned = self._resolve_local(module)
        if found is None:
            return []  # planned file: checked again once written
        defined = self._names_of(found)
        if defined is None:
            return []
        for alias in names:
            if alias.name == "*" or alias.name in defined:
                continue
            submodule, sub_planned = self._resolve_local(f"{module}.{alias.name}")
            if submodule or sub_planned:
                continue
            issues.append(
                CheckIssue(
                    path=path,
                    line=line,
                    code="IMP002",
                    message=f"'{alias.name}' is not defined in '{module}' ({found})",
                ),
            )
        return issues


def check_imports(
    ws: Workspace,
    paths: Iterable[str],
    dependencies: Iterable[str],
    planned: Iterable[str] = (),
) -> list[CheckIssue]:
    """Check that imports in ``paths`` resolve (see module docstring).

    ``planned`` lists manifest files not generated yet: imports pointing to them
    are accepted for now and verified once they exist.
    """
    checker = _ImportChecker(ws, dependencies, planned)
    issues: list[CheckIssue] = []
    for path in paths:
        if path.endswith(".py"):
            issues += checker.check_file(path)
    return issues


def run_static_checks(
    ws: Workspace,
    paths: Iterable[str],
    dependencies: Iterable[str],
    planned: Iterable[str] = (),
) -> list[CheckIssue]:
    """ruff + import resolution on ``paths``."""
    paths = list(paths)
    return run_ruff(ws, paths) + check_imports(ws, paths, dependencies, planned)


# ---------------------------------------------------------------------------
# Interface summary (curated context for the LLM)
# ---------------------------------------------------------------------------


def interface_summary(source: str) -> str:
    """Signatures of top-level classes/functions — a compact view of a module.

    Given to the LLM instead of full file contents to keep the prompt small.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return "(syntax error)"
    lines: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
            returns = f" -> {ast.unparse(node.returns)}" if node.returns else ""
            lines.append(f"{prefix} {node.name}({ast.unparse(node.args)}){returns}")
        elif isinstance(node, ast.ClassDef):
            bases = ", ".join(ast.unparse(b) for b in node.bases)
            lines.append(f"class {node.name}({bases}):")
            for item in node.body:
                if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                    lines.append(f"    {item.target.id}: {ast.unparse(item.annotation)}")
                elif isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef):
                    lines.append(f"    def {item.name}({ast.unparse(item.args)})")
        elif isinstance(node, ast.Assign) and all(isinstance(t, ast.Name) for t in node.targets):
            lines.append(f"{', '.join(t.id for t in node.targets)} = ...")  # type: ignore[attr-defined]
    return "\n".join(lines) or "(no top-level definitions)"
