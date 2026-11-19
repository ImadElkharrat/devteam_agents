"""Tests for scripts/update_report.py (works on a temporary copy of the report)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load_script():
    spec = importlib.util.spec_from_file_location(
        "update_report", ROOT / "scripts" / "update_report.py"
    )
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


def test_inserts_latest_benchmark(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = _load_script()
    report = tmp_path / "rapport.md"
    report.write_text(
        "intro\n<!-- BENCHMARK:START -->\nold\n<!-- BENCHMARK:END -->\nend\n", encoding="utf-8"
    )
    for name, score in (("benchmark-20260101-000000", "11"), ("benchmark-20260202-000000", "99")):
        d = tmp_path / "reports" / name
        d.mkdir(parents=True)
        (d / "summary.md").write_text(
            f"# Benchmark results\n\n## Table\n\nscore {score}\n", encoding="utf-8"
        )
    monkeypatch.setattr(script, "ROOT", tmp_path)
    monkeypatch.setattr(script, "REPORT", report)
    monkeypatch.setattr(sys, "argv", ["update_report.py"])

    assert script.main() == 0
    text = report.read_text(encoding="utf-8")
    assert "score 99" in text  # most recent benchmark
    assert "score 11" not in text
    assert "old" not in text
    assert "#### Table" in text  # headings demoted under section 6.4
    assert text.startswith("intro\n")
    assert text.endswith("end\n")


def test_no_benchmark(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = _load_script()
    monkeypatch.setattr(script, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["update_report.py"])
    assert script.main() == 2


def test_report_has_markers() -> None:
    text = (ROOT / "docs" / "report" / "rapport_final.md").read_text(encoding="utf-8")
    assert "<!-- BENCHMARK:START -->" in text
    assert "<!-- BENCHMARK:END -->" in text


def test_report_images_exist() -> None:
    import re  # noqa: PLC0415

    text = (ROOT / "docs" / "report" / "rapport_final.md").read_text(encoding="utf-8")
    images = re.findall(r"!\[[^\]]*\]\((img/[^)]+)\)", text)
    assert len(images) >= 10
    missing = [i for i in images if not (ROOT / "docs" / "report" / i).is_file()]
    assert missing == []
