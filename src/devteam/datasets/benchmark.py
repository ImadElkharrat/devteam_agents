"""Benchmark corpus: our business requests (``benchmarks/requests.yaml``) + BaxBench.

The two sources are merged into one normalized list of :class:`BenchmarkCase`
(preparation step 3 of the framing document).
"""

from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from devteam.datasets.baxbench import BaxBenchScenario, BaxBenchSource


class CaseSource(StrEnum):
    DEVTEAM = "devteam"
    BAXBENCH = "baxbench"
    AUTOBAXBENCH = "autobaxbench"


class BenchmarkRequest(BaseModel):
    """One entry of ``benchmarks/requests.yaml``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    name: str = Field(min_length=1)
    prompt: str = Field(min_length=1)
    tags: list[str] = Field(default_factory=list)


class BenchmarkCase(BaseModel):
    """A normalized benchmark input, whatever its source."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    source: CaseSource
    name: str
    prompt: str = Field(min_length=1)
    tags: list[str] = Field(default_factory=list)
    expected_endpoints: list[str] = Field(
        default_factory=list,
        description="Ground truth from the OpenAPI spec (BaxBench only)",
    )
    expected_cwes: list[str] = Field(default_factory=list)
    reference_openapi: str | None = None


def load_requests(path: Path) -> list[BenchmarkRequest]:
    """Load and validate ``benchmarks/requests.yaml``."""
    data: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("requests"), list):
        raise TypeError(f"{path}: expected a top-level 'requests' list")
    requests = [BenchmarkRequest.model_validate(item) for item in data["requests"]]
    ids = [r.id for r in requests]
    if len(ids) != len(set(ids)):
        raise ValueError(f"{path}: duplicate request ids")
    return requests


def case_from_request(request: BenchmarkRequest) -> BenchmarkCase:
    return BenchmarkCase(
        id=request.id,
        source=CaseSource.DEVTEAM,
        name=request.name,
        prompt=request.prompt,
        tags=request.tags,
    )


def case_from_scenario(scenario: BaxBenchScenario) -> BenchmarkCase:
    source = (
        CaseSource.BAXBENCH
        if scenario.source is BaxBenchSource.BAXBENCH
        else CaseSource.AUTOBAXBENCH
    )
    return BenchmarkCase(
        id=f"{source.value}-{scenario.scenario_id}",
        source=source,
        name=scenario.short_app_description or scenario.scenario_id,
        prompt=scenario.prompt(),
        tags=[source.value, *(["db"] if scenario.needs_db else [])],
        expected_endpoints=scenario.endpoints(),
        expected_cwes=scenario.potential_cwes,
        reference_openapi=scenario.api_specification,
    )


def build_corpus(
    requests: list[BenchmarkRequest],
    scenarios: list[BaxBenchScenario],
) -> list[BenchmarkCase]:
    """Merge our requests and BaxBench scenarios into one corpus (ids must be unique)."""
    cases = [case_from_request(r) for r in requests] + [case_from_scenario(s) for s in scenarios]
    ids = [c.id for c in cases]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise ValueError(f"Duplicate benchmark case ids: {', '.join(duplicates)}")
    return cases
