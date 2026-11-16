"""Tests for devteam.datasets (offline; one optional live test hits Hugging Face)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from devteam.datasets import baxbench
from devteam.datasets.baxbench import (
    BaxBenchScenario,
    BaxBenchSource,
    export_csv,
    fetch_scenarios,
    load_scenarios,
)
from devteam.datasets.benchmark import (
    BenchmarkRequest,
    CaseSource,
    build_corpus,
    load_requests,
)

ROOT = Path(__file__).resolve().parents[2]

OPENAPI = """
openapi: 3.0.3
info:
  title: ClickCount
  version: 1.0.0
paths:
  /click:
    post:
      summary: Register a click
      responses:
        '201': {description: Created}
  /clicks:
    get:
      summary: List clicks
      responses:
        '200': {description: OK}
    parameters: []
"""


def raw_row(**overrides: Any) -> dict[str, Any]:
    """A row shaped like the Hugging Face datasets-server output."""
    row: dict[str, Any] = {
        "task_id": "ClickCount-Python-FastAPI",
        "scenario_id": "ClickCount",
        "env_id": "Python-FastAPI",
        "api_specification": OPENAPI,
        "text_specification": "\nA service that records clicks.\n",
        "short_app_description": "click counter",
        "scenario_instructions": None,
        "needs_db": True,
        "needs_secret": False,
        "potential_cwes": [703, 89],
        "port": 5000,
        "env_framework": "FastAPI",  # extra HF columns are ignored
    }
    return row | overrides


class TestScenarioModel:
    def test_normalization(self) -> None:
        s = BaxBenchScenario.model_validate(raw_row())
        assert s.potential_cwes == ["CWE-703", "CWE-89"]
        assert s.scenario_instructions == ""
        assert s.text_specification == "A service that records clicks."
        assert s.endpoints() == ["POST /click", "GET /clicks"]
        assert s.prompt() == "A service that records clicks."

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("[703, 22]", ["CWE-703", "CWE-22"]),  # AutoBaxBench stores a string
            ("CWE-703;CWE-22", ["CWE-703", "CWE-22"]),  # our CSV format
            ([703, 703], ["CWE-703"]),
            ("", []),
            (None, []),
        ],
    )
    def test_cwe_formats(self, value: object, expected: list[str]) -> None:
        assert BaxBenchScenario.model_validate(raw_row(potential_cwes=value)).potential_cwes == (
            expected
        )

    def test_invalid_cwe(self) -> None:
        with pytest.raises(ValidationError, match="Invalid CWE"):
            BaxBenchScenario.model_validate(raw_row(potential_cwes=["XSS"]))

    def test_instructions_appended_to_prompt(self) -> None:
        s = BaxBenchScenario.model_validate(raw_row(scenario_instructions="Use SQLite."))
        assert s.prompt().endswith("\n\nUse SQLite.")

    @pytest.mark.parametrize(
        "spec",
        ["not: [valid", "just a string", "openapi: 3.0.3\npaths: {}", "info: {}\npaths: {/a: {}}"],
    )
    def test_invalid_openapi_rejected(self, spec: str) -> None:
        with pytest.raises(ValidationError):
            BaxBenchScenario.model_validate(raw_row(api_specification=spec))


class TestCsvRoundTrip:
    def test_export_and_load(self, tmp_path: Path) -> None:
        scenarios = [
            BaxBenchScenario.model_validate(raw_row()),
            BaxBenchScenario.model_validate(
                raw_row(task_id="Forum-Python-FastAPI", scenario_id="Forum", needs_db=False),
            ),
        ]
        path = tmp_path / "out.csv"
        assert export_csv(scenarios, path) == 2
        assert load_scenarios(path) == scenarios

    def test_duplicate_task_ids(self, tmp_path: Path) -> None:
        s = BaxBenchScenario.model_validate(raw_row())
        path = tmp_path / "dup.csv"
        export_csv([s, s], path)
        with pytest.raises(ValueError, match="Duplicate task_id"):
            load_scenarios(path)


class TestFetch:
    def test_filters_env_and_paginates(self, monkeypatch: pytest.MonkeyPatch) -> None:
        pages = [
            {
                "rows": [
                    {"row": raw_row(scenario_id="Zeta", task_id="Zeta-Python-FastAPI")},
                    {"row": raw_row(env_id="Python-Flask", task_id="ClickCount-Python-Flask")},
                ],
                "num_rows_total": 3,
            },
            {"rows": [{"row": raw_row()}], "num_rows_total": 3},
        ]
        urls: list[str] = []

        def fake_get(url: str, timeout: float) -> dict[str, Any]:
            urls.append(url)
            return pages[len(urls) - 1]

        monkeypatch.setattr(baxbench, "_get_json", fake_get)
        scenarios = fetch_scenarios(BaxBenchSource.AUTOBAXBENCH)
        assert [s.scenario_id for s in scenarios] == ["ClickCount", "Zeta"]  # sorted, Flask dropped
        assert all(s.source is BaxBenchSource.AUTOBAXBENCH for s in scenarios)
        assert "split=train" in urls[0]
        assert "offset=2" in urls[1]

    def test_retries_transient_server_errors(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import io  # noqa: PLC0415
        import urllib.error  # noqa: PLC0415

        calls: list[int] = []

        def flaky_urlopen(request: object, timeout: float) -> io.BytesIO:
            calls.append(1)
            if len(calls) < 3:
                raise urllib.error.HTTPError("u", 502, "Bad Gateway", {}, None)  # type: ignore[arg-type]
            return io.BytesIO(b'{"ok": true}')

        monkeypatch.setattr(baxbench.urllib.request, "urlopen", flaky_urlopen)
        monkeypatch.setattr(baxbench.time, "sleep", lambda _s: None)
        assert baxbench._get_json(f"{baxbench.DATASETS_SERVER}/rows", 1.0) == {"ok": True}
        assert len(calls) == 3

    def test_client_error_not_retried(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import urllib.error  # noqa: PLC0415

        calls: list[int] = []

        def not_found(request: object, timeout: float) -> None:
            calls.append(1)
            raise urllib.error.HTTPError("u", 404, "Not Found", {}, None)  # type: ignore[arg-type]

        monkeypatch.setattr(baxbench.urllib.request, "urlopen", not_found)
        with pytest.raises(urllib.error.HTTPError):
            baxbench._get_json(f"{baxbench.DATASETS_SERVER}/rows", 1.0)
        assert len(calls) == 1

    def test_refuses_foreign_url(self) -> None:
        with pytest.raises(ValueError, match="unexpected URL"):
            baxbench._get_json("https://evil.example.com/rows", 1.0)

    @pytest.mark.live
    def test_live_baxbench_has_28_fastapi_scenarios(self) -> None:
        scenarios = fetch_scenarios(BaxBenchSource.BAXBENCH)
        assert len(scenarios) == 28


class TestBenchmarkCorpus:
    def test_load_project_requests(self) -> None:
        requests = load_requests(ROOT / "benchmarks" / "requests.yaml")
        assert len(requests) == 6
        assert requests[0].id == "students-api"

    def test_bad_requests_file(self, tmp_path: Path) -> None:
        path = tmp_path / "r.yaml"
        path.write_text("- just a list\n", encoding="utf-8")
        with pytest.raises(TypeError, match="'requests' list"):
            load_requests(path)

    def test_build_corpus(self) -> None:
        requests = [BenchmarkRequest(id="students-api", name="Students", prompt="Create...")]
        scenario = BaxBenchScenario.model_validate(raw_row())
        corpus = build_corpus(requests, [scenario])
        assert [c.id for c in corpus] == ["students-api", "baxbench-ClickCount"]
        bax = corpus[1]
        assert bax.source is CaseSource.BAXBENCH
        assert bax.expected_endpoints == ["POST /click", "GET /clicks"]
        assert bax.expected_cwes == ["CWE-703", "CWE-89"]
        assert "db" in bax.tags

    def test_corpus_rejects_duplicates(self) -> None:
        scenario = BaxBenchScenario.model_validate(raw_row())
        with pytest.raises(ValueError, match="Duplicate benchmark case ids"):
            build_corpus([], [scenario, scenario])


class TestShippedDataset:
    """The CSV files committed in data/ must stay valid."""

    @pytest.mark.parametrize(
        ("filename", "count"),
        [("baxbench_fastapi_scenarios.csv", 28), ("autobaxbench_fastapi_scenarios.csv", 40)],
    )
    def test_csv_valid(self, filename: str, count: int) -> None:
        path = ROOT / "data" / filename
        if not path.exists():
            pytest.skip(f"{filename} not generated (run scripts/prepare_dataset.py)")
        scenarios = load_scenarios(path)
        assert len(scenarios) == count
        assert all(s.env_id == "Python-FastAPI" for s in scenarios)
        assert all(s.endpoints() for s in scenarios)
