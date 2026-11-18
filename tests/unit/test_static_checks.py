"""Tests for devteam.tools.static_checks."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from devteam.memory.workspace import Workspace
from devteam.tools.static_checks import (
    check_imports,
    interface_summary,
    provided_imports,
    run_ruff,
    run_static_checks,
)

if TYPE_CHECKING:
    from pathlib import Path

DEPS = ["fastapi", "sqlalchemy", "python-dotenv"]


@pytest.fixture
def ws(tmp_path: Path) -> Workspace:
    ws = Workspace(tmp_path, "run", use_git=False)
    ws.write_file("app/__init__.py", "")
    ws.write_file("app/models/__init__.py", "")
    ws.write_file(
        "app/models/student.py",
        "from sqlalchemy.orm import Mapped\n\nclass Student:\n    id: Mapped[int]\n\nLIMIT = 3\n",
    )
    return ws


def codes(issues: list) -> list[str]:
    return sorted(i.code for i in issues)


class TestProvidedImports:
    def test_aliases_and_transitive(self) -> None:
        names = provided_imports(["python-dotenv", "FastAPI", "email_validator", "unknown-pkg"])
        assert {"dotenv", "fastapi", "starlette", "pydantic", "email_validator"} <= names
        assert "unknown_pkg" in names


class TestRuff:
    def test_clean(self, ws: Workspace) -> None:
        assert run_ruff(ws, ["app/models/student.py"]) == []

    def test_syntax_error_and_undefined_name(self, ws: Workspace) -> None:
        ws.write_file("app/a.py", "def f(:\n")
        ws.write_file("app/b.py", "print(missing)\n")
        issues = run_ruff(ws, ["app/a.py", "app/b.py"])
        assert {i.path for i in issues} == {"app/a.py", "app/b.py"}
        assert "F821" in codes(issues)

    def test_style_is_ignored(self, ws: Workspace) -> None:
        ws.write_file("app/style.py", "import os\nx=1\n")  # unused import, no spaces
        assert run_ruff(ws, ["app/style.py"]) == []

    def test_non_python_ignored(self, ws: Workspace) -> None:
        ws.write_file("README.md", "# hi\n")
        assert run_ruff(ws, ["README.md"]) == []


class TestImports:
    def test_valid_imports(self, ws: Workspace) -> None:
        ws.write_file(
            "app/main.py",
            "import os\nimport fastapi\nfrom starlette import status\n"
            "from dotenv import load_dotenv\n"
            "from app.models.student import Student, LIMIT\nfrom app.models import student\n"
            "from .models.student import Mapped\n",
        )
        assert check_imports(ws, ["app/main.py"], DEPS) == []

    def test_missing_module(self, ws: Workspace) -> None:
        ws.write_file("app/main.py", "from app.ghost import x\nimport app.nothing\n")
        assert codes(check_imports(ws, ["app/main.py"], DEPS)) == ["IMP001", "IMP001"]

    def test_missing_name(self, ws: Workspace) -> None:
        ws.write_file("app/main.py", "from app.models.student import Teacher\n")
        issues = check_imports(ws, ["app/main.py"], DEPS)
        assert codes(issues) == ["IMP002"]
        assert "Teacher" in issues[0].message

    def test_undeclared_dependency(self, ws: Workspace) -> None:
        ws.write_file("app/main.py", "import requests\nfrom jose import jwt\n")
        assert codes(check_imports(ws, ["app/main.py"], DEPS)) == ["DEP001", "DEP001"]

    def test_planned_files_accepted_until_written(self, ws: Workspace) -> None:
        ws.write_file("app/main.py", "from app.routers.students import router\n")
        assert check_imports(ws, ["app/main.py"], DEPS, planned=["app/routers/students.py"]) == []
        assert codes(check_imports(ws, ["app/main.py"], DEPS)) == ["IMP001"]

    def test_relative_parent_import(self, ws: Workspace) -> None:
        ws.write_file("app/routers/__init__.py", "")
        ws.write_file("app/routers/r.py", "from ..models.student import Student\n")
        assert check_imports(ws, ["app/routers/r.py"], DEPS) == []

    def test_conditional_definitions_count(self, ws: Workspace) -> None:
        ws.write_file(
            "app/cfg.py", "try:\n    import tomllib as toml\nexcept ImportError:\n    toml = None\n"
        )
        ws.write_file("app/main.py", "from app.cfg import toml\n")
        assert check_imports(ws, ["app/main.py"], DEPS) == []

    def test_combined(self, ws: Workspace) -> None:
        ws.write_file("app/main.py", "import requests\nprint(nope)\n")
        assert codes(run_static_checks(ws, ["app/main.py"], DEPS)) == ["DEP001", "F821"]


class TestInterfaceSummary:
    def test_signatures(self) -> None:
        src = (
            "X = 1\nclass A(Base):\n    id: int\n    def m(self, y: int): pass\n"
            "async def f(a: str) -> int:\n    return 1\n"
        )
        summary = interface_summary(src)
        assert "class A(Base):" in summary
        assert "    id: int" in summary
        assert "async def f(a: str) -> int" in summary
        assert "X = ..." in summary
        assert "return 1" not in summary

    def test_syntax_error(self) -> None:
        assert interface_summary("def (") == "(syntax error)"
