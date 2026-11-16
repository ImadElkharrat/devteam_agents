"""BaxBench scenarios: real backend-generation benchmark (ETH Zurich SRI Lab + LogicStar).

Source: https://huggingface.co/datasets/LogicStar/BaxBench (MIT), extension
https://huggingface.co/datasets/eth-sri/AutoBaxBench (MIT).
Paper: "BaxBench: Can LLMs Generate Correct and Secure Backends?" (arXiv:2502.11844).

v1 of devteam only targets ``env_id == "Python-FastAPI"``. Each scenario gives:
* ``text_specification``  → input for the Analyst,
* ``api_specification``   → OpenAPI ground truth for the Architect's API contract,
* ``potential_cwes``      → vulnerabilities the Security agent should guard against.

Fetching uses the public Hugging Face *datasets-server* REST API with the standard
library only, so no heavy dependency (pandas/pyarrow) is needed.
"""

import ast
import csv
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable, Iterator
from enum import StrEnum
from pathlib import Path
from typing import Any, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

FASTAPI_ENV_ID = "Python-FastAPI"
DATASETS_SERVER = "https://datasets-server.huggingface.co"
HTTP_METHODS = ("get", "post", "put", "patch", "delete")
MAX_ATTEMPTS = 4


class BaxBenchSource(StrEnum):
    """Hugging Face dataset a scenario comes from (value = dataset id)."""

    BAXBENCH = "LogicStar/BaxBench"
    AUTOBAXBENCH = "eth-sri/AutoBaxBench"

    @property
    def hf_split(self) -> str:
        """Split name on the Hub (BaxBench only has 'test', AutoBaxBench only 'train')."""
        return "test" if self is BaxBenchSource.BAXBENCH else "train"


# Columns of the exported CSV, in order.
CSV_COLUMNS = (
    "task_id",
    "scenario_id",
    "env_id",
    "source",
    "short_app_description",
    "text_specification",
    "api_specification",
    "scenario_instructions",
    "potential_cwes",
    "needs_db",
    "needs_secret",
    "port",
)


def _parse_cwes(value: Any) -> list[str]:
    """Normalize ``[703, 22]``, ``"[703, 22]"`` or ``"CWE-703;CWE-22"`` to ``CWE-NNN`` strings."""
    if value is None or value == "":
        return []
    items: Iterable[Any]
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("["):
            items = ast.literal_eval(text)
        else:
            items = [p for p in text.replace(",", ";").split(";") if p.strip()]
    else:
        items = value
    result: list[str] = []
    for item in items:
        number = str(item).strip().upper().removeprefix("CWE-")
        if not number.isdigit():
            raise ValueError(f"Invalid CWE identifier: {item!r}")
        cwe = f"CWE-{int(number)}"
        if cwe not in result:
            result.append(cwe)
    return result


class BaxBenchScenario(BaseModel):
    """One validated BaxBench scenario."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    task_id: str = Field(min_length=1)
    scenario_id: str = Field(min_length=1)
    env_id: str = Field(min_length=1)
    source: BaxBenchSource = BaxBenchSource.BAXBENCH
    short_app_description: str = ""
    text_specification: str = Field(min_length=1)
    api_specification: str = Field(min_length=1)
    scenario_instructions: str = ""
    potential_cwes: list[str] = Field(default_factory=list)
    needs_db: bool = False
    needs_secret: bool = False
    port: int = Field(default=5000, ge=1, le=65535)

    @field_validator("potential_cwes", mode="before")
    @classmethod
    def _normalize_cwes(cls, value: Any) -> list[str]:
        return _parse_cwes(value)

    @field_validator("scenario_instructions", "short_app_description", mode="before")
    @classmethod
    def _none_to_empty(cls, value: Any) -> str:
        return "" if value is None or value == "None" else str(value)

    @field_validator("text_specification", "api_specification", "scenario_instructions")
    @classmethod
    def _strip(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def _valid_openapi(self) -> Self:
        spec = self.openapi()
        if "openapi" not in spec or not isinstance(spec.get("paths"), dict) or not spec["paths"]:
            raise ValueError(f"{self.task_id}: api_specification is not an OpenAPI document")
        return self

    def openapi(self) -> dict[str, Any]:
        """The parsed OpenAPI document."""
        try:
            doc = yaml.safe_load(self.api_specification)
        except yaml.YAMLError as exc:
            raise ValueError(f"{self.task_id}: invalid YAML in api_specification: {exc}") from exc
        if not isinstance(doc, dict):
            raise ValueError(f"{self.task_id}: api_specification must be a YAML mapping")  # noqa: TRY004
        return doc

    def endpoints(self) -> list[str]:
        """Expected endpoints as ``"METHOD /path"``, e.g. ``"POST /click"``."""
        return [
            f"{method.upper()} {path}"
            for path, operations in self.openapi()["paths"].items()
            if isinstance(operations, dict)
            for method in operations
            if method.lower() in HTTP_METHODS
        ]

    def prompt(self) -> str:
        """Natural-language request sent to the pipeline."""
        if self.scenario_instructions:
            return f"{self.text_specification}\n\n{self.scenario_instructions}"
        return self.text_specification

    def to_csv_row(self) -> dict[str, str]:
        data = self.model_dump(mode="json")
        data["potential_cwes"] = ";".join(self.potential_cwes)
        return {col: str(data[col]) for col in CSV_COLUMNS}


# ---------------------------------------------------------------------------
# Hugging Face fetch
# ---------------------------------------------------------------------------


def _get_json(url: str, timeout: float) -> dict[str, Any]:
    if not url.startswith(DATASETS_SERVER):
        raise ValueError(f"Refusing to fetch unexpected URL: {url}")
    request = urllib.request.Request(  # noqa: S310 - URL prefix checked above
        url,
        headers={"User-Agent": "devteam-dataset-prep"},
    )
    for attempt in range(MAX_ATTEMPTS):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
                return json.loads(response.read().decode("utf-8"))  # type: ignore[no-any-return]
        except urllib.error.HTTPError as exc:
            if exc.code < 500 or attempt == MAX_ATTEMPTS - 1:  # noqa: PLR2004 - 5xx = server
                raise
        except urllib.error.URLError:
            if attempt == MAX_ATTEMPTS - 1:
                raise
        time.sleep(2**attempt)  # transient Hub error: back off and retry
    raise RuntimeError("unreachable")


def iter_hub_rows(
    source: BaxBenchSource,
    *,
    page_size: int = 100,
    timeout: float = 30.0,
) -> Iterator[dict[str, Any]]:
    """Yield raw rows of a BaxBench dataset from the Hugging Face datasets-server."""
    offset = 0
    while True:
        query = urllib.parse.urlencode(
            {
                "dataset": source.value,
                "config": "default",
                "split": source.hf_split,
                "offset": offset,
                "length": page_size,
            },
        )
        page = _get_json(f"{DATASETS_SERVER}/rows?{query}", timeout)
        rows = page.get("rows", [])
        for item in rows:
            yield item["row"]
        offset += len(rows)
        if not rows or offset >= int(page.get("num_rows_total", 0)):
            return


def fetch_scenarios(
    source: BaxBenchSource = BaxBenchSource.BAXBENCH,
    *,
    env_id: str = FASTAPI_ENV_ID,
    timeout: float = 30.0,
) -> list[BaxBenchScenario]:
    """Download and validate all scenarios of ``source`` for one framework."""
    scenarios = [
        BaxBenchScenario.model_validate({**row, "source": source})
        for row in iter_hub_rows(source, timeout=timeout)
        if row.get("env_id") == env_id
    ]
    return sorted(scenarios, key=lambda s: s.scenario_id)


# ---------------------------------------------------------------------------
# CSV import / export
# ---------------------------------------------------------------------------


def export_csv(scenarios: Iterable[BaxBenchScenario], path: Path) -> int:
    """Write scenarios to a UTF-8 CSV. Returns the number of rows written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for scenario in scenarios:
            writer.writerow(scenario.to_csv_row())
            count += 1
    return count


def load_scenarios(path: Path) -> list[BaxBenchScenario]:
    """Load and validate scenarios from a CSV produced by :func:`export_csv`."""
    with path.open(encoding="utf-8", newline="") as handle:
        scenarios = [BaxBenchScenario.model_validate(row) for row in csv.DictReader(handle)]
    ids = [s.task_id for s in scenarios]
    if len(ids) != len(set(ids)):
        raise ValueError(f"Duplicate task_id in {path}")
    return scenarios
