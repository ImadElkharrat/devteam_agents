"""Unit tests for devteam.dashboard (Streamlit dashboard helpers, Phase 8)."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import patch

from devteam.dashboard import load_baxbench_catalog, render_dashboard

if TYPE_CHECKING:
    from pathlib import Path


def test_load_baxbench_catalog(tmp_path: Path) -> None:
    catalog = load_baxbench_catalog(tmp_path)
    assert isinstance(catalog, dict)


def test_render_dashboard_without_streamlit() -> None:
    # When streamlit is not importable, it should print instructions and exit gracefully
    with patch.dict("sys.modules", {"streamlit": None}):
        render_dashboard()
