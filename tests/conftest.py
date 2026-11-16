"""Shared fixtures: reference artifacts for the students-API demo."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from devteam.memory.store import MemoryStore
from devteam.protocol.artifacts import (
    AcceptanceCriterion,
    Column,
    DataEntity,
    Dependency,
    Design,
    Endpoint,
    EntityField,
    FileSpec,
    FunctionalRequirement,
    NonFunctionalRequirement,
    Specification,
    Table,
)

if TYPE_CHECKING:
    from pathlib import Path
    from uuid import UUID


@pytest.fixture
def sample_spec() -> Specification:
    return Specification(
        title="Student management API",
        summary="CRUD API to manage students.",
        functional_requirements=[
            FunctionalRequirement(
                id="FR-001",
                title="Create student",
                description="An authenticated user can create a student.",
                acceptance_criteria=[
                    AcceptanceCriterion(
                        given="a valid payload",
                        when="POST /students",
                        then="201 and the student is returned",
                    ),
                ],
            ),
            FunctionalRequirement(
                id="FR-002",
                title="Unique email",
                description="Two students cannot share an email.",
                acceptance_criteria=[
                    AcceptanceCriterion(
                        given="an existing email",
                        when="POST /students",
                        then="409",
                    ),
                ],
            ),
        ],
        non_functional_requirements=[
            NonFunctionalRequirement(
                id="NFR-001",
                category="security",
                description="Write operations require authentication.",
            ),
        ],
        entities=[
            DataEntity(
                name="Student",
                fields=[
                    EntityField(name="id", type="int"),
                    EntityField(name="email", type="str", unique=True),
                ],
            ),
        ],
        assumptions=["SQLite is acceptable for v1."],
    )


@pytest.fixture
def sample_design() -> Design:
    return Design(
        architecture_style="layered",
        file_manifest=[
            FileSpec(path="app/main.py", purpose="FastAPI app", requirement_ids=["FR-001"]),
            FileSpec(path="app/models.py", purpose="ORM models", requirement_ids=["FR-002"]),
        ],
        data_model=[
            Table(
                name="students",
                columns=[
                    Column(name="id", type="INTEGER", primary_key=True),
                    Column(name="email", type="TEXT", unique=True),
                ],
                requirement_ids=["FR-002"],
            ),
        ],
        api_contract=[
            Endpoint(
                method="POST",
                path="/students",
                summary="Create a student",
                status_codes={201: "Created", 409: "Email exists"},
                auth_required=True,
                requirement_ids=["FR-001", "NFR-001"],
            ),
        ],
        dependencies=[Dependency(name="fastapi", version="0.115.0")],
    )


@pytest.fixture
def store(tmp_path: Path) -> MemoryStore:
    return MemoryStore(tmp_path / "memory.db")


@pytest.fixture
def run_id(store: MemoryStore) -> UUID:
    return store.create_run("Create a student management API")
